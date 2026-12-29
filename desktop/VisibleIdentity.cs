namespace PatchCue.Desktop;

// User-visible Windows identity. Technical identifiers (AppId, mutexes, service
// token, on-disk paths, and project/binary names) stay PatchCue.
internal static class VisibleIdentity
{
    public const string Name = "Dawnfold";
    public const string Tagline = "A personal newspaper";
    public const string WindowTitle = Name + " — " + Tagline;
    public const string OpenTab = "Open " + Name;
    public const string Exit = "Exit " + Name;
    public const string AlreadyRunning = Name + " is already running at the edge of your desktop.";
    public const string UpdatePrompt = "Install the verified update and restart " + Name + "? Save any draft first.";
    public const string TabLabel = "D A W N F O L D";
}
