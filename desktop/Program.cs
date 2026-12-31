namespace PatchCue.Desktop;

internal static class Program
{
    [STAThread]
    private static void Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        try
        {
            var options = DesktopOptions.Parse(args);
            using var instance = new Mutex(false, $@"Local\PatchCue.News.{options.Port}");
            bool acquired;
            try
            {
                acquired = instance.WaitOne(0);
            }
            catch (AbandonedMutexException)
            {
                acquired = true;
            }
            if (!acquired)
            {
                MessageBox.Show(VisibleIdentity.AlreadyRunning,
                    VisibleIdentity.Name, MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }

            try
            {
                if (options.NewsDatabase is null && options.Port == 8765 && !options.StartOpen)
                {
                    using var updates = new Updates();
                    try
                    {
                        if (updates.FindLocal() is { } installer)
                        {
                            updates.Install(installer);
                            return;
                        }
                    }
                    catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException or
                        System.Security.Cryptography.CryptographicException or System.ComponentModel.Win32Exception)
                    {
                        // The current edition remains available if a staged update cannot be opened.
                    }
                }

                using var service = new LocalNewsService(options);
                using var window = new DesktopWindow(service, options);
                Application.Run(window);
            }
            finally
            {
                instance.ReleaseMutex();
            }
        }
        catch (ArgumentException error)
        {
            MessageBox.Show(error.Message, VisibleIdentity.Name, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }
}

internal sealed record DesktopOptions(int Port, string? NewsDatabase, bool StartOpen)
{
    public string ProfileDirectory => NewsDatabase is { } database
        ? database + ".dawnfold-desktop"
        : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PatchCue");

    public static DesktopOptions Parse(string[] args)
    {
        var port = 8765;
        string? database = null;
        var startOpen = false;
        for (var i = 0; i < args.Length; i++)
        {
            switch (args[i])
            {
                case "--open":
                    startOpen = true;
                    break;
                case "--port" when i + 1 < args.Length && int.TryParse(args[i + 1], out var value)
                    && value is > 0 and <= 65535:
                    port = value;
                    i++;
                    break;
                case "--news-db" when i + 1 < args.Length && !args[i + 1].StartsWith("--"):
                    database = Path.GetFullPath(args[++i]);
                    break;
                default:
                    throw new ArgumentException("Usage: PatchCue.Desktop [--open] [--port PORT] [--news-db PATH]");
            }
        }
        return new DesktopOptions(port, database, startOpen);
    }
}
