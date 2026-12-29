namespace PatchCue.Desktop;

internal static class ReleasePolicy
{
    private const string LegacyFilePrefix = "PatchCue-Setup-";
    private const string FilePrefix = "Dawnfold-Setup-";
    private const string FileSuffix = "-x64.exe";
    private static readonly Version DawnfoldFileNameVersion = new(0, 3, 0);

    public static Version? Parse(string? tag)
    {
        if (tag is null || tag.Length is < 6 or > 32 || tag[0] != 'v' ||
            !Version.TryParse(tag[1..], out var version) || version.Major < 0 || version.Minor < 0 ||
            version.Build < 0 || version.Revision != -1 || tag != $"v{version}")
        {
            return null;
        }
        return version;
    }

    public static string FileName(Version version)
    {
        // Installer assets use PatchCue-Setup-<version>-x64.exe before 0.3.0
        // and Dawnfold-Setup-<version>-x64.exe from 0.3.0 onward.
        var prefix = version.CompareTo(DawnfoldFileNameVersion) >= 0 ? FilePrefix : LegacyFilePrefix;
        return $"{prefix}{version.ToString(3)}{FileSuffix}";
    }

    public static Version? ParseFileName(string? fileName)
    {
        if (fileName is null || !fileName.EndsWith(FileSuffix, StringComparison.Ordinal))
        {
            return null;
        }
        var prefix = fileName.StartsWith(FilePrefix, StringComparison.Ordinal) ? FilePrefix :
            fileName.StartsWith(LegacyFilePrefix, StringComparison.Ordinal) ? LegacyFilePrefix : null;
        if (prefix is null || fileName.Length <= prefix.Length + FileSuffix.Length)
        {
            return null;
        }
        var middle = fileName[prefix.Length..^FileSuffix.Length];
        var version = Parse("v" + middle);
        return version is not null && FileName(version) == fileName ? version : null;
    }
}
