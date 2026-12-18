// fraud-detection-service: claim fraud scoring for Lakeside Mutual (.NET 8 minimal API, port 8230).
using System.Text.Json;
using LakesideMutual.Fraud.Flags;
using LakesideMutual.Fraud.Scoring;
using LakesideMutual.Fraud.Telemetry;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;

var builder = WebApplication.CreateBuilder(args);

// Listen on 8230 unless ASPNETCORE_URLS / ASPNETCORE_HTTP_PORTS say otherwise (the Dockerfile sets ASPNETCORE_URLS).
if (string.IsNullOrEmpty(builder.Configuration["urls"]) && string.IsNullOrEmpty(builder.Configuration["http_ports"]))
{
    builder.WebHost.UseUrls("http://+:8230");
}

// ---- Logging: JSON console (text when LOG_FORMAT=text), scopes include TraceId/SpanId ----------
builder.Logging.ClearProviders();
builder.Logging.Configure(options =>
    options.ActivityTrackingOptions = ActivityTrackingOptions.TraceId | ActivityTrackingOptions.SpanId | ActivityTrackingOptions.ParentId);
if (string.Equals(Environment.GetEnvironmentVariable("LOG_FORMAT"), "text", StringComparison.OrdinalIgnoreCase))
{
    builder.Logging.AddSimpleConsole(options =>
    {
        options.IncludeScopes = true;
        options.SingleLine = true;
        options.UseUtcTimestamp = true;
        options.TimestampFormat = "yyyy-MM-ddTHH:mm:ss.fffZ ";
    });
}
else
{
    builder.Logging.AddJsonConsole(options =>
    {
        options.IncludeScopes = true;
        options.UseUtcTimestamp = true;
        options.TimestampFormat = "yyyy-MM-ddTHH:mm:ss.fffZ";
        options.JsonWriterOptions = new JsonWriterOptions { Indented = false };
    });
}

// Per-request framework logs and the flag poller's HttpClient logs are noise in this demo.
builder.Logging.AddFilter("Microsoft.AspNetCore", LogLevel.Warning);
builder.Logging.AddFilter("System.Net.Http.HttpClient", LogLevel.Warning);

// ---- OpenTelemetry (docs/ARCHITECTURE.md §6.2-6.4) ---------------------------------------------
var otel = OtelExportConfig.Resolve();
var autoInstrumentation = bool.TryParse(Environment.GetEnvironmentVariable("OTEL_AUTO_INSTRUMENTATION"), out var autoFlag) && autoFlag;

if (otel.Enabled)
{
    var openTelemetry = builder.Services.AddOpenTelemetry()
        .ConfigureResource(FraudResource.Configure);

    // Metrics are exported whenever the target is not "none".
    openTelemetry.WithMetrics(metrics =>
    {
        metrics
            .AddMeter(FraudTelemetry.SourceName)
            .AddView("fraud.score", new ExplicitBucketHistogramConfiguration { Boundaries = FraudTelemetry.ScoreBuckets });
        if (autoInstrumentation)
        {
            metrics.AddAspNetCoreInstrumentation().AddHttpClientInstrumentation();
        }

        metrics.AddOtlpExporter((exporterOptions, readerOptions) =>
        {
            otel.Apply(exporterOptions, OtlpSignal.Metrics);
            if (otel.Temporality is { } temporality)
            {
                readerOptions.TemporalityPreference = temporality;
            }
        });
    });

    // Traces: OneAgent by default; OTel only in the opt-in "OTel-only" mode.
    if (autoInstrumentation)
    {
        openTelemetry.WithTracing(tracing => tracing
            .AddSource(FraudTelemetry.SourceName)
            .AddAspNetCoreInstrumentation(options =>
            {
                options.RecordException = true;
                options.Filter = context => !context.Request.Path.StartsWithSegments("/health");
            })
            .AddHttpClientInstrumentation(options =>
            {
                // Do not trace the background flag polling.
                options.FilterHttpRequestMessage = request =>
                    request.RequestUri is null || !request.RequestUri.AbsolutePath.StartsWith("/api/flags", StringComparison.Ordinal);
            })
            .AddOtlpExporter(exporterOptions => otel.Apply(exporterOptions, OtlpSignal.Traces)));
    }
}

// ---- Services --------------------------------------------------------------------------------
builder.Services.AddHttpClient(FlagClient.HttpClientName, client => client.Timeout = TimeSpan.FromSeconds(3));
builder.Services.AddSingleton<FlagClient>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<FlagClient>());
builder.Services.AddSingleton<ProblemPatterns>();
builder.Services.AddSingleton<FraudScorer>();
builder.Services.AddSingleton<FraudTelemetry>();

var app = builder.Build();

if (otel.Enabled)
{
    // Logged once; headers (the token) are never logged.
    app.Logger.LogInformation(
        "OpenTelemetry export configured: target={OtelTarget} endpoint={OtelEndpoint} protocol={OtelProtocol} metrics={OtelMetrics} traces={OtelTraces}",
        otel.Target,
        otel.Endpoint,
        otel.ProtocolName,
        "enabled",
        autoInstrumentation ? "enabled (OTEL_AUTO_INSTRUMENTATION=true)" : "disabled (OneAgent)");
}
else
{
    app.Logger.LogInformation("OpenTelemetry export disabled (target=none): {Reason}", otel.Reason);
}

// ---- Endpoints ---------------------------------------------------------------------------------
app.MapGet("/health", () => Results.Ok(new { status = "ok" }));

app.MapPost("/api/fraud/score", async (
    FraudScoreRequest request,
    FraudScorer scorer,
    ProblemPatterns patterns,
    FraudTelemetry telemetry,
    ILogger<Program> logger,
    CancellationToken cancellationToken) =>
{
    if (double.IsNaN(request.Amount) || double.IsInfinity(request.Amount) || request.Amount < 0)
    {
        return Results.BadRequest(new { error = "amount must be a non-negative number" });
    }

    using var scope = logger.BeginScope(new Dictionary<string, object?>
    {
        ["claim.id"] = request.ClaimId,
        ["customer.id"] = request.CustomerId,
        ["policy.id"] = request.PolicyId,
    });

    using var activity = FraudTelemetry.ActivitySource.StartActivity("fraud.score.model");
    activity?.SetTag("fraud.claim.id", request.ClaimId);
    activity?.SetTag("fraud.claim.type", request.ClaimType);

    // Problem patterns (no-ops unless their flags are enabled). May throw on purpose.
    await patterns.ApplyAsync(cancellationToken);

    var assessment = scorer.Score(request);
    var claimType = string.IsNullOrWhiteSpace(request.ClaimType) ? "other" : request.ClaimType.Trim().ToLowerInvariant();
    telemetry.Record(claimType, assessment.Decision, assessment.Score);

    activity?.SetTag("fraud.score", assessment.Score);
    activity?.SetTag("fraud.decision", assessment.Decision);

    var level = assessment.Decision == FraudScorer.Approve ? LogLevel.Information : LogLevel.Warning;
    logger.Log(
        level,
        "Claim {ClaimId} scored {FraudScore} -> {FraudDecision} ({ClaimType}, amount {Amount}): {Reasons}",
        request.ClaimId,
        assessment.Score,
        assessment.Decision,
        claimType,
        request.Amount,
        string.Join("; ", assessment.Reasons));

    return Results.Ok(new FraudScoreResponse(request.ClaimId, assessment.Score, assessment.Decision, assessment.Reasons));
});

app.Run();
