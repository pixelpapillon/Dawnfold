using System.ComponentModel;
using System.Diagnostics;
using System.Net.Http;
using System.Net.Http.Json;

namespace PatchCue.Desktop;

internal sealed class LocalNewsService(DesktopOptions options) : IDisposable
{
    private readonly HttpClient client = new(new SocketsHttpHandler
    {
        UseProxy = false,
        AllowAutoRedirect = false,
    }) { Timeout = TimeSpan.FromSeconds(1) };
    private Process? child;
    private readonly string instance = Guid.NewGuid().ToString("N");
    private static string BundledPython => Path.Combine(AppContext.BaseDirectory, "python", "python.exe");

    public Uri Address { get; } = new($"http://127.0.0.1:{options.Port}/");

    public async Task EnsureStartedAsync(CancellationToken cancellationToken)
    {
        if (await IsReadyAsync(cancellationToken))
        {
            if (options.NewsDatabase is not null && child is null)
            {
                throw new InvalidOperationException(
                    $"This port already has a {VisibleIdentity.Name} service. Choose another port to use a different database.");
            }
            return;
        }

        if (child?.HasExited != false)
        {
            child?.Dispose();
            child = Launch();
        }
        for (var attempt = 0; attempt < 25; attempt++)
        {
            if (await IsReadyAsync(cancellationToken))
            {
                return;
            }
            if (child.HasExited)
            {
                throw new InvalidOperationException(
                    $"{VisibleIdentity.Name} could not start. Check Python 3.11 or newer and the local port, then retry.");
            }
            await Task.Delay(180, cancellationToken);
        }
        throw new InvalidOperationException("The local news service took too long to respond.");
    }

    private async Task<bool> IsReadyAsync(CancellationToken cancellationToken)
    {
        try
        {
            using var response = await client.GetAsync(new Uri(Address, "api/health"), cancellationToken);
            if (!response.IsSuccessStatusCode || response.Content.Headers.ContentType?.MediaType != "application/json")
            {
                return false;
            }
            var service = await response.Content.ReadFromJsonAsync<Dictionary<string, string>>(
                cancellationToken: cancellationToken);
            if (service?.GetValueOrDefault("service") != "patchcue-news")
            {
                throw new InvalidOperationException($"Another service is using the {VisibleIdentity.Name} port.");
            }
            if (File.Exists(BundledPython) && service.GetValueOrDefault("instance") != instance)
            {
                throw new InvalidOperationException($"Another {VisibleIdentity.Name} service is running. Close it, then reconnect.");
            }
            return true;
        }
        catch (HttpRequestException)
        {
            return false;
        }
        catch (System.Text.Json.JsonException)
        {
            return false;
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            return false;
        }
    }

    private Process Launch()
    {
        var configured = Environment.GetEnvironmentVariable("PATCHCUE_PYTHON");
        var bundled = File.Exists(BundledPython);
        var executables = bundled ? [BundledPython]
            : string.IsNullOrWhiteSpace(configured) ? ["py", "python"] : new[] { configured };
        foreach (var executable in executables)
        {
            var start = new ProcessStartInfo(executable)
            {
                WorkingDirectory = bundled ? AppContext.BaseDirectory : FindSourceDirectory(),
                CreateNoWindow = true,
                UseShellExecute = false,
            };
            start.Environment["PATCHCUE_INSTANCE"] = instance;
            if (bundled)
            {
                start.ArgumentList.Add("-I");
            }
            if (executable == "py")
            {
                start.ArgumentList.Add("-3");
            }
            foreach (var argument in new[] { "-B", "-m", "patchcue", "sidebar", "--port", options.Port.ToString() })
            {
                start.ArgumentList.Add(argument);
            }
            if (options.NewsDatabase is not null)
            {
                start.ArgumentList.Add("--news-db");
                start.ArgumentList.Add(options.NewsDatabase);
            }
            try
            {
                if (Process.Start(start) is { } process)
                {
                    return process;
                }
            }
            catch (Win32Exception)
            {
                // Try the other standard Windows entry point if the launcher is missing.
            }
        }
        throw new InvalidOperationException("Install Python 3.11 or newer, or set PATCHCUE_PYTHON to python.exe.");
    }

    private static string FindSourceDirectory()
    {
        for (var folder = new DirectoryInfo(AppContext.BaseDirectory); folder is not null; folder = folder.Parent)
        {
            if (File.Exists(Path.Combine(folder.FullName, "patchcue", "__main__.py")))
            {
                return folder.FullName;
            }
        }
        return Environment.CurrentDirectory;
    }

    public void Dispose()
    {
        if (child is not null)
        {
            try
            {
                if (!child.HasExited)
                {
                    child.Kill(entireProcessTree: true);
                }
            }
            catch (InvalidOperationException)
            {
                // The process exited between HasExited and Kill.
            }
            child.Dispose();
        }
        client.Dispose();
    }
}
