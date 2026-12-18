using System.Diagnostics;
using System.Diagnostics.Metrics;

namespace LakesideMutual.Fraud.Telemetry;

/// <summary>Meter "LakesideMutual.Fraud" and the matching ActivitySource.</summary>
public sealed class FraudTelemetry : IDisposable
{
    public const string SourceName = "LakesideMutual.Fraud";

    /// <summary>Spans for the scoring model. Exported by OTel when OTEL_AUTO_INSTRUMENTATION=true;
    /// OneAgent can also capture them through the .NET Activity API.</summary>
    public static readonly ActivitySource ActivitySource = new(SourceName, FraudResource.ServiceVersion);

    /// <summary>Histogram boundaries for fraud.score (0..1).</summary>
    public static readonly double[] ScoreBuckets = { 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0 };

    private readonly Meter _meter;
    private readonly Histogram<double> _score;
    private readonly Counter<long> _decisions;

    public FraudTelemetry()
    {
        _meter = new Meter(SourceName, FraudResource.ServiceVersion);
        _score = _meter.CreateHistogram<double>("fraud.score", unit: "1", description: "Fraud score per scored claim (0-1)");
        _decisions = _meter.CreateCounter<long>("fraud.decisions", unit: "{decision}", description: "Fraud decisions by outcome");
    }

    public void Record(string claimType, string decision, double score)
    {
        var claimTypeTag = new KeyValuePair<string, object?>("claim_type", claimType);
        var decisionTag = new KeyValuePair<string, object?>("decision", decision);
        _score.Record(score, claimTypeTag, decisionTag);
        _decisions.Add(1, claimTypeTag, decisionTag);
    }

    public void Dispose() => _meter.Dispose();
}
