using System.Collections.Frozen;

namespace Jellyfin.Plugin.Edl.Services;

/// <summary>
/// The category tokens an MCF cue payload may name, grouped by family, matching Editarr's
/// <c>MCF_CATEGORY_TO_FAMILY</c>. Tokens are case-sensitive.
/// </summary>
internal static class McfCategories
{
    /// <summary>
    /// The 97 tokens every supported version accepts. Copied from Editarr's
    /// <c>tests/fixtures/mcf/category-registry-v1.json</c> (SHA-256 230c2588…14b873).
    /// </summary>
    public static readonly FrozenSet<string> Legacy = new[]
    {
        "commercial", "advertBreak", "consumerism", "productPlacement",
        "discrimination", "adultism", "antisemitism", "genderism", "homophobia", "misandry", "misogyny", "racism",
        "sexism", "supremacism", "transphobia", "xenophobia",
        "dispensable", "idiocy", "tedious",
        "drugs", "alcohol", "antipsychotics", "cigarettes", "depressants", "gambling", "hallucinogens", "stimulants",
        "fear", "accident", "acrophobia", "aliens", "arachnophobia", "astraphobia", "aviophobia", "chemophobia",
        "claustrophobia", "coulrophobia", "cynophobia", "death", "dentophobia", "emetophobia", "enochlophobia",
        "explosion", "fire", "gerascophobia", "ghosts", "grave", "hemophobia", "hylophobia", "melissophobia",
        "misophonia", "musophobia", "mysophobia", "nosocomephobia", "nyctophobia", "siderodromophobia",
        "thalassophobia", "vampires",
        "language", "blasphemy", "nameCalling", "sexualDialogue", "swearing", "vulgarity",
        "nudity", "bareButtocks", "exposedGenitalia", "fullNudity", "toplessness",
        "sex", "adultery", "analSex", "coitus", "kissing", "masturbation", "objectification", "oralSex",
        "premaritalSex", "promiscuity", "prostitution",
        "violence", "choking", "crueltyToAnimals", "culturalViolence", "desecration", "emotionalViolence", "kicking",
        "massacre", "murder", "punching", "rape", "slapping", "slavery", "stabbing", "torture", "warfare", "weapons",
    }.ToFrozenSet(StringComparer.Ordinal);

    /// <summary>
    /// The nine tokens that require a MovieContentFilter 1.1.1 header, Editarr's <c>MCF_1_1_1_CATEGORIES</c>
    /// as described in its <c>docs/mcf-1.1.1.md</c>.
    /// </summary>
    public static readonly FrozenSet<string> Version111 = new[]
    {
        "sizeism", "ableism", "ageism",
        "other",
        "innuendo",
        "immodesty",
        "sexualRape",
        "gore", "abuse",
    }.ToFrozenSet(StringComparer.Ordinal);

    /// <summary>All 106 tokens a 1.1.1 document may name.</summary>
    public static readonly FrozenSet<string> Tokens = Legacy.Union(Version111).ToFrozenSet(StringComparer.Ordinal);
}
