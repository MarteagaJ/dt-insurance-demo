using System.Diagnostics;
using System.Runtime.CompilerServices;
using LakesideMutual.Fraud.Flags;
using LakesideMutual.Fraud.Telemetry;

namespace LakesideMutual.Fraud.Scoring;

/// <summary>Thrown by the simulated model during the fraud.exceptionStorm pattern.</summary>
public sealed class FraudModelException : Exception
{
    public FraudModelException(string message)
        : base(message)
    {
    }
}

/// <summary>
/// Problem patterns owned by fraud-detection-service (docs/ARCHITECTURE.md §5.3):
/// <c>fraud.slowScoring</c> (CPU-bound loop plus delayMs) and <c>fraud.exceptionStorm</c>
/// (throw and catch several exceptions per request; percent% bubble up as HTTP 500).
/// </summary>
public sealed class ProblemPatterns
{
    public const string SlowScoringKey = "fraud.slowScoring";
    public const string ExceptionStormKey = "fraud.exceptionStorm";

    private readonly FlagClient _flags;
    private readonly ILogger<ProblemPatterns> _logger;

    /// <summary>Result of the CPU loop; published so the JIT cannot optimize the loop away.</summary>
    public static double CpuSink { get; private set; }

    public ProblemPatterns(FlagClient flags, ILogger<ProblemPatterns> logger)
    {
        _flags = flags;
        _logger = logger;
    }

    public async Task ApplyAsync(CancellationToken cancellationToken)
    {
        if (_flags.TryGetEnabled(SlowScoringKey, out var slow))
        {
            var delayMs = Math.Clamp(slow.GetInt("delayMs", 2000), 0, 60_000);
            var cpuMs = Math.Clamp(delayMs / 4, 100, 1500);
            Tag(SlowScoringKey);
            _logger.LogWarning(
                "Problem pattern {FlagKey} active: CPU-bound scoring for {CpuMs} ms plus {DelayMs} ms delay",
                SlowScoringKey,
                cpuMs,
                delayMs);
            BurnCpu(TimeSpan.FromMilliseconds(cpuMs));
            await Task.Delay(delayMs, cancellationToken);
        }

        if (_flags.TryGetEnabled(ExceptionStormKey, out var storm))
        {
            var percent = Math.Clamp(storm.GetInt("percent", 25), 0, 100);
            Tag(ExceptionStormKey);

            var count = Random.Shared.Next(5, 13);
            var caught = 0;
            for (var i = 0; i < count; i++)
            {
                try
                {
                    EvaluateModelFeature(i);
                }
                catch (FraudModelException)
                {
                    caught++;
                }
            }

            _logger.LogWarning(
                "Problem pattern {FlagKey} active: threw and caught {ExceptionCount} model exceptions",
                ExceptionStormKey,
                caught);

            if (Random.Shared.Next(100) < percent)
            {
                _logger.LogWarning(
                    "Problem pattern {FlagKey}: letting a model exception bubble up as HTTP 500 ({Percent}% of requests)",
                    ExceptionStormKey,
                    percent);
                // Deliberately unhandled: ASP.NET Core answers 500 and OneAgent / OTel record the exception.
                throw new FraudModelException("Fraud model feature store returned an inconsistent result (exception storm)");
            }
        }
    }

    private static void Tag(string flagKey)
    {
        // OTel semantic convention; also visible to OneAgent through the Activity API.
        var current = Activity.Current;
        if (current is null)
        {
            return;
        }

        current.SetTag("feature_flag.key", flagKey);

        // When the current activity is the service's own "fraud.score.model" span, tag the
        // request (server) span too, so the flag shows up on the service call itself.
        if (current.Source.Name == FraudTelemetry.SourceName)
        {
            current.Parent?.SetTag("feature_flag.key", flagKey);
        }
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    private static void EvaluateModelFeature(int featureIndex)
    {
        throw new FraudModelException($"Model feature #{featureIndex} could not be evaluated: feature store timeout");
    }

    private static void BurnCpu(TimeSpan duration)
    {
        var stopwatch = Stopwatch.StartNew();
        var acc = 0.0;
        long i = 1;
        while (stopwatch.Elapsed < duration)
        {
            for (var j = 0; j < 20_000; j++, i++)
            {
                acc += Math.Sqrt(i) * Math.Sin(i);
            }
        }

        CpuSink = acc;
    }
}
