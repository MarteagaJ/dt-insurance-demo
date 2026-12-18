using System.Globalization;
using System.Text.Json;

namespace LakesideMutual.Fraud.Flags;

/// <summary>A flag as returned by feature-flag-service.</summary>
public sealed class FeatureFlag
{
    public string Key { get; set; } = string.Empty;

    public bool Enabled { get; set; }

    public string? Service { get; set; }

    public Dictionary<string, JsonElement>? Params { get; set; }

    /// <summary>Integer parameter, or <paramref name="defaultValue"/> when missing or invalid.</summary>
    public int GetInt(string name, int defaultValue)
    {
        if (Params is null || !Params.TryGetValue(name, out var value))
        {
            return defaultValue;
        }

        switch (value.ValueKind)
        {
            case JsonValueKind.Number:
                if (value.TryGetInt32(out var i))
                {
                    return i;
                }

                if (value.TryGetDouble(out var d) && !double.IsNaN(d))
                {
                    return (int)Math.Clamp(d, int.MinValue, int.MaxValue);
                }

                break;
            case JsonValueKind.String:
                var s = value.GetString();
                if (int.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out var si))
                {
                    return si;
                }

                if (double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out var sd) && !double.IsNaN(sd))
                {
                    return (int)Math.Clamp(sd, int.MinValue, int.MaxValue);
                }

                break;
        }

        return defaultValue;
    }

    internal string ParamsJson()
    {
        if (Params is null || Params.Count == 0)
        {
            return "{}";
        }

        return JsonSerializer.Serialize(new SortedDictionary<string, JsonElement>(Params, StringComparer.Ordinal));
    }
}

/// <summary>
/// Feature-flag client (docs/ARCHITECTURE.md §5.2): polls GET {FLAG_SERVICE_URL}/api/flags every
/// FLAG_POLL_INTERVAL_SECONDS, caches the result and fails open (every flag disabled) when the
/// flag service is unreachable.
/// </summary>
public sealed class FlagClient : BackgroundService
{
    public const string HttpClientName = "feature-flags";

    private static readonly JsonSerializerOptions JsonOptions = new(JsonSerializerDefaults.Web);

    private readonly HttpClient _http;
    private readonly ILogger<FlagClient> _logger;
    private readonly Uri _flagsUri;
    private readonly TimeSpan _interval;

    private volatile Dictionary<string, FeatureFlag> _flags = new(StringComparer.Ordinal);
    private bool _failing; // only touched by the polling loop

    public FlagClient(IHttpClientFactory httpClientFactory, ILogger<FlagClient> logger)
    {
        _http = httpClientFactory.CreateClient(HttpClientName);
        _logger = logger;

        var baseUrl = Environment.GetEnvironmentVariable("FLAG_SERVICE_URL");
        if (string.IsNullOrWhiteSpace(baseUrl))
        {
            baseUrl = "http://feature-flag-service:8200";
        }

        _flagsUri = new Uri(baseUrl.Trim().TrimEnd('/') + "/api/flags");

        var seconds = 5;
        if (int.TryParse(Environment.GetEnvironmentVariable("FLAG_POLL_INTERVAL_SECONDS"), NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsed) && parsed > 0)
        {
            seconds = parsed;
        }

        _interval = TimeSpan.FromSeconds(seconds);
    }

    /// <summary>Returns true and the flag when it exists and is enabled.</summary>
    public bool TryGetEnabled(string key, out FeatureFlag flag)
    {
        var snapshot = _flags;
        if (snapshot.TryGetValue(key, out var found) && found.Enabled)
        {
            flag = found;
            return true;
        }

        flag = new FeatureFlag { Key = key };
        return false;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        _logger.LogInformation("Feature flag client started: {FlagsUrl} every {IntervalSeconds}s", _flagsUri, _interval.TotalSeconds);
        using var timer = new PeriodicTimer(_interval);
        try
        {
            do
            {
                await PollAsync(stoppingToken);
            }
            while (await timer.WaitForNextTickAsync(stoppingToken));
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
        {
            // shutting down
        }
    }

    private async Task PollAsync(CancellationToken cancellationToken)
    {
        Dictionary<string, FeatureFlag> next;
        try
        {
            var list = await _http.GetFromJsonAsync<FlagList>(_flagsUri, JsonOptions, cancellationToken);
            next = new Dictionary<string, FeatureFlag>(StringComparer.Ordinal);
            foreach (var flag in list?.Flags ?? new List<FeatureFlag>())
            {
                if (!string.IsNullOrEmpty(flag.Key))
                {
                    next[flag.Key] = flag;
                }
            }

            if (_failing)
            {
                _logger.LogInformation("Feature flag service reachable again at {FlagsUrl}", _flagsUri);
            }

            _failing = false;
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex)
        {
            if (!_failing)
            {
                _logger.LogWarning(
                    "Feature flag service unreachable at {FlagsUrl}, treating every flag as disabled (fail open): {Error}",
                    _flagsUri,
                    ex.Message);
            }

            _failing = true;
            next = new Dictionary<string, FeatureFlag>(StringComparer.Ordinal);
        }

        Apply(next);
    }

    private void Apply(Dictionary<string, FeatureFlag> next)
    {
        var previous = _flags;
        _flags = next;

        foreach (var key in previous.Keys.Union(next.Keys, StringComparer.Ordinal))
        {
            previous.TryGetValue(key, out var before);
            next.TryGetValue(key, out var after);
            var wasEnabled = before?.Enabled ?? false;
            var isEnabled = after?.Enabled ?? false;
            var paramsChanged = isEnabled && (before?.ParamsJson() ?? "{}") != (after?.ParamsJson() ?? "{}");
            if (wasEnabled == isEnabled && !paramsChanged)
            {
                continue;
            }

            _logger.LogInformation(
                "feature flag {FlagKey} changed: enabled={FlagEnabled} params={FlagParams}",
                key,
                isEnabled ? "true" : "false",
                after?.ParamsJson() ?? "{}");
        }
    }

    internal sealed class FlagList
    {
        public List<FeatureFlag>? Flags { get; set; }
    }
}
