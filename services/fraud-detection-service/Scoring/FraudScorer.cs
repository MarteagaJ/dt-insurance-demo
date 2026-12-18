using System.Globalization;
using System.Text;

namespace LakesideMutual.Fraud.Scoring;

/// <summary>POST /api/fraud/score request body.</summary>
public sealed record FraudScoreRequest(
    string? ClaimId,
    string? CustomerId,
    string? PolicyId,
    string? ClaimType,
    double Amount,
    string? Description);

/// <summary>POST /api/fraud/score response body.</summary>
public sealed record FraudScoreResponse(
    string? ClaimId,
    double Score,
    string Decision,
    IReadOnlyList<string> Reasons);

/// <summary>Scoring result.</summary>
public sealed record FraudAssessment(double Score, string Decision, IReadOnlyList<string> Reasons);

/// <summary>
/// Deterministic-but-varied heuristic "model": amount versus a per-claim-type threshold,
/// suspicious keywords in the description, a stable per-customer risk derived from a hash of
/// the customer ID, a few small signals, and a little random noise.
/// Decision: approve (&lt; 0.7), review (0.7-0.9), reject (&gt; 0.9).
/// </summary>
public sealed class FraudScorer
{
    public const string Approve = "approve";
    public const string Review = "review";
    public const string Reject = "reject";

    private const double DefaultThreshold = 25_000;

    private static readonly Dictionary<string, double> Thresholds = new(StringComparer.OrdinalIgnoreCase)
    {
        ["auto"] = 15_000,
        ["home"] = 50_000,
        ["life"] = 250_000,
        ["health"] = 20_000,
    };

    private static readonly (string Keyword, double Weight)[] Keywords =
    {
        ("cash only", 0.15),
        ("no witnesses", 0.15),
        ("no witness", 0.12),
        ("total loss", 0.12),
        ("stolen", 0.10),
        ("theft", 0.10),
        ("lost receipt", 0.10),
        ("no receipt", 0.10),
        ("fire", 0.07),
        ("urgent", 0.08),
        ("immediately", 0.06),
        ("overseas", 0.08),
        ("abroad", 0.08),
        ("cash", 0.06),
        ("unknown", 0.05),
        ("jewelry", 0.06),
        ("jewellery", 0.06),
        ("rental", 0.04),
    };

    public FraudAssessment Score(FraudScoreRequest request)
    {
        var reasons = new List<string>();
        var claimType = string.IsNullOrWhiteSpace(request.ClaimType) ? "other" : request.ClaimType.Trim().ToLowerInvariant();
        var amount = Math.Max(0, request.Amount);
        var description = request.Description ?? string.Empty;
        var score = 0.05; // base rate

        // 1. Amount versus the typical threshold for the claim type.
        var threshold = Thresholds.TryGetValue(claimType, out var t) ? t : DefaultThreshold;
        var ratio = amount / threshold;
        double amountScore;
        if (ratio <= 0.5)
        {
            amountScore = ratio * 0.2;
        }
        else if (ratio <= 1.0)
        {
            amountScore = 0.1 + ((ratio - 0.5) * 0.4);
        }
        else
        {
            amountScore = Math.Min(0.55, 0.3 + ((ratio - 1.0) * 0.15));
            reasons.Add(string.Format(
                CultureInfo.InvariantCulture,
                "Claim amount {0:N0} exceeds the typical {1} claim threshold of {2:N0}",
                amount,
                claimType,
                threshold));
        }

        score += amountScore;

        // 2. Suspicious keywords in the description (capped).
        var lowered = description.ToLowerInvariant();
        var keywordScore = 0.0;
        var matched = new List<string>();
        foreach (var (keyword, weight) in Keywords)
        {
            if (lowered.Contains(keyword, StringComparison.Ordinal) && !matched.Any(m => m.Contains(keyword, StringComparison.Ordinal)))
            {
                keywordScore += weight;
                matched.Add(keyword);
            }
        }

        if (matched.Count > 0)
        {
            score += Math.Min(0.35, keywordScore);
            reasons.Add("Description contains risk indicators: " + string.Join(", ", matched));
        }

        // 3. Stable per-customer risk (same customer, same contribution).
        var customerRisk = StableUnitHash(request.CustomerId ?? string.Empty) * 0.25;
        score += customerRisk;
        if (customerRisk > 0.18)
        {
            reasons.Add("Customer has an elevated historical risk profile");
        }

        // 4. Small signals.
        if (description.Trim().Length < 15)
        {
            score += 0.05;
            reasons.Add("Sparse claim description");
        }

        if (amount >= 1_000 && amount % 1_000 == 0)
        {
            score += 0.05;
            reasons.Add("Round claim amount");
        }

        // 5. A little noise so identical claims do not always score identically.
        score += (Random.Shared.NextDouble() * 0.08) - 0.04;

        score = Math.Round(Math.Clamp(score, 0.0, 1.0), 3);
        var decision = score < 0.7 ? Approve : score <= 0.9 ? Review : Reject;
        if (reasons.Count == 0)
        {
            reasons.Add("No significant risk indicators");
        }

        return new FraudAssessment(score, decision, reasons);
    }

    /// <summary>FNV-1a hash of the input mapped to [0, 1). string.GetHashCode is randomized per process.</summary>
    private static double StableUnitHash(string value)
    {
        const uint offsetBasis = 2166136261;
        const uint prime = 16777619;
        var hash = offsetBasis;
        foreach (var b in Encoding.UTF8.GetBytes(value))
        {
            hash ^= b;
            hash *= prime;
        }

        return (hash % 10_000) / 10_000.0;
    }
}
