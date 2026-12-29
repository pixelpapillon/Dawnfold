using System.Diagnostics;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace PatchCue.Desktop;

internal sealed class Updates : IDisposable
{
    private const int MaxBytes = 120 * 1024 * 1024;
    private const int MaxSignatureBytes = 1024;
    private const int MaxMarkerBytes = 512;
    private const int MaxReleaseBytes = 256 * 1024;
    private const int MaxPublicKeyBytes = 16 * 1024;
    private const string StagingDirectoryName = ".staging";
    private const string MarkerSuffix = ".ready";

    private readonly HttpClient http;
    private readonly string channel;
    private readonly Version current = typeof(Updates).Assembly.GetName().Version!;
    private readonly string publicKey = Path.Combine(AppContext.BaseDirectory, "release.pub");
    private readonly string repository = Path.Combine(AppContext.BaseDirectory, "release-source.txt");

    public Updates(string? directory = null) : this(directory, null)
    {
    }

    internal Updates(string? directory, HttpMessageHandler? handler)
    {
        channel = Path.GetFullPath(directory ?? Path.Combine(Environment.GetFolderPath(
            Environment.SpecialFolder.LocalApplicationData), "PatchCue", "releases"));
        http = handler is null ? new HttpClient() : new HttpClient(handler, disposeHandler: true);
        http.Timeout = TimeSpan.FromSeconds(60);
        http.DefaultRequestHeaders.UserAgent.ParseAdd("PatchCue/" + current.ToString(3));
    }

    public async Task<string?> CheckAsync(CancellationToken token)
    {
        if (!File.Exists(publicKey)) return null;
        Directory.CreateDirectory(channel);
        CleanupInterruptedTransfers();
        if (File.Exists(repository))
        {
            var repo = (await File.ReadAllTextAsync(repository, token)).Trim();
            await DownloadAsync(repo, token);
        }
        return FindLocal();
    }

    public string? FindLocal()
    {
        if (!File.Exists(publicKey) || !Directory.Exists(channel)) return null;
        CleanupInterruptedTransfers();
        // Discover both legacy PatchCue-Setup-* and Dawnfold-Setup-* basenames;
        // ReleasePolicy.ParseFileName accepts exactly the canonical name per version.
        return Directory.EnumerateFiles(channel, "*-Setup-*-x64.exe")
            .Select(file => new { File = file, Version = ReleasePolicy.ParseFileName(Path.GetFileName(file)) })
            .Where(item => item.Version is { } version && version > current)
            .OrderByDescending(item => item.Version)
            .Select(item => item.File)
            .FirstOrDefault(file => IsPublished(file, Path.GetFileName(file)));
    }

    private bool IsPublished(string path, string name, Stream? opened = null)
    {
        if (!TryVerify(path, name, opened, out var digest)) return false;
        var marker = MarkerPath(path);
        if (File.Exists(marker) && !MarkerMatches(marker, name, digest)) return false;
        return true;
    }

    private bool Verified(string path, string name, Stream? opened = null) =>
        TryVerify(path, name, opened, out _);

    private bool TryVerify(string path, string name, Stream? opened, out string digest)
    {
        digest = string.Empty;
        try
        {
            var signature = new FileInfo(path + ".sig");
            if (!signature.Exists || signature.Length is <= 0 or > MaxSignatureBytes) return false;
            if (opened is null)
            {
                var installer = new FileInfo(path);
                if (!installer.Exists || installer.Length > MaxBytes) return false;
            }
            else if (opened.CanSeek && opened.Length > MaxBytes)
            {
                return false;
            }
            var signed = ReadBounded(path + ".sig", MaxSignatureBytes);
            if (signed is null || signed.Length == 0) return false;
            var key = ReadBounded(publicKey, MaxPublicKeyBytes);
            if (key is null || key.Length == 0) return false;
            string? hash;
            if (opened is null)
            {
                using var stream = new FileStream(path, FileMode.Open, FileAccess.Read,
                    FileShare.Read | FileShare.Delete, 81920, FileOptions.SequentialScan);
                hash = HashBounded(stream);
            }
            else
            {
                hash = HashBounded(opened);
            }
            if (hash is null) return false;
            using var rsa = RSA.Create();
            rsa.ImportSubjectPublicKeyInfo(key, out _);
            var message = Encoding.UTF8.GetBytes(name + "\n" + hash);
            var verified = rsa.VerifyData(message, signed, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
            if (verified) digest = hash;
            return verified;
        }
        catch (CryptographicException)
        {
            digest = string.Empty;
            return false;
        }
        catch (IOException)
        {
            digest = string.Empty;
            return false;
        }
        catch (UnauthorizedAccessException)
        {
            digest = string.Empty;
            return false;
        }
    }

    private static string? HashBounded(Stream stream)
    {
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        var buffer = new byte[81920];
        long total = 0;
        int read;
        while ((read = stream.Read(buffer, 0, buffer.Length)) > 0)
        {
            total += read;
            if (total > MaxBytes) return null;
            hash.AppendData(buffer, 0, read);
        }
        return Convert.ToHexString(hash.GetHashAndReset());
    }

    private static byte[]? ReadBounded(string path, int limit)
    {
        try
        {
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read,
                FileShare.Read | FileShare.Delete, 4096, FileOptions.SequentialScan);
            if (stream.Length > limit) return null;
            var buffer = new byte[limit];
            var total = 0;
            while (total < limit)
            {
                var read = stream.Read(buffer, total, limit - total);
                if (read == 0) break;
                total += read;
            }
            if (stream.ReadByte() != -1) return null;
            return total == buffer.Length ? buffer : buffer[..total];
        }
        catch (IOException)
        {
            return null;
        }
        catch (UnauthorizedAccessException)
        {
            return null;
        }
    }

    private static string MarkerPath(string path) => path + MarkerSuffix;

    private static byte[] MarkerBytes(string name, string digest) =>
        Encoding.UTF8.GetBytes(name + "\n" + digest + "\n");

    private static bool MarkerMatches(string path, string name, string digest)
    {
        var bytes = ReadBounded(path, MaxMarkerBytes);
        return bytes is not null && bytes.AsSpan().SequenceEqual(MarkerBytes(name, digest));
    }

    private static void WriteMarkerFile(string path, string name, string digest)
    {
        var bytes = MarkerBytes(name, digest);
        using var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
        file.Write(bytes, 0, bytes.Length);
        file.Flush(flushToDisk: true);
    }

    private async Task DownloadAsync(string repo, CancellationToken token)
    {
        if (!Regex.IsMatch(repo, @"^[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+$"))
            throw new InvalidDataException("Invalid release repository.");
        using var release = JsonDocument.Parse(await ReadTextAsync(
            $"https://api.github.com/repos/{repo}/releases/latest", MaxReleaseBytes, token));
        var tag = release.RootElement.GetProperty("tag_name").GetString();
        var version = ReleasePolicy.Parse(tag);
        if (version is null || version <= current) return;
        var name = ReleasePolicy.FileName(version);
        var destination = Path.Combine(channel, name);
        var marker = MarkerPath(destination);
        if (IsPublished(destination, name))
        {
            if (!File.Exists(marker)) TryWriteMarker(destination, name, version);
            return;
        }
        var prefix = $"https://github.com/{repo}/releases/download/{tag}/";
        var staging = CreateAttempt(version, name);
        try
        {
            await FetchAsync(prefix + name + ".sig", staging.Signature, MaxSignatureBytes, token);
            await FetchAsync(prefix + name, staging.Installer, MaxBytes, token);
            if (!TryVerify(staging.Installer, name, null, out var digest))
                throw new InvalidDataException("Update signature did not match.");
            WriteMarkerFile(staging.Marker, name, digest);
            // Publish the installer before its signature and marker so a concurrent cleanup
            // can never observe a published signature whose installer is not in place yet.
            // The marker is overwritten atomically last; deleting it first could leave a
            // delete-pending name that blocks concurrent readers while they still hold handles.
            File.Move(staging.Installer, destination, true);
            File.Move(staging.Signature, destination + ".sig", true);
            File.Move(staging.Marker, marker, true);
        }
        finally
        {
            staging.Dispose();
        }
    }

    private void TryWriteMarker(string destination, string name, Version version)
    {
        if (!TryVerify(destination, name, null, out var digest)) return;
        try
        {
            using var attempt = CreateAttempt(version, name);
            WriteMarkerFile(attempt.Marker, name, digest);
            File.Move(attempt.Marker, MarkerPath(destination), true);
        }
        catch (IOException)
        {
        }
        catch (UnauthorizedAccessException)
        {
        }
    }

    private StagingAttempt CreateAttempt(Version version, string name)
    {
        var root = Path.Combine(channel, StagingDirectoryName);
        for (var attempt = 0; ; attempt++)
        {
            string? directory = null;
            try
            {
                Directory.CreateDirectory(root);
                directory = Path.Combine(root, $"{version.ToString(3)}-{Guid.NewGuid():N}");
                Directory.CreateDirectory(directory);
                var guard = new FileStream(Path.Combine(directory, "lock"), FileMode.CreateNew,
                    FileAccess.Write, FileShare.None);
                return new StagingAttempt(directory, guard, name);
            }
            catch (IOException) when (attempt < 3)
            {
                // A concurrent cleanup may remove an unlocked staging directory while it is being created.
                if (directory is not null)
                {
                    try
                    {
                        if (Directory.Exists(directory)) Directory.Delete(directory, true);
                    }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
            }
        }
    }

    private void CleanupInterruptedTransfers()
    {
        if (!Directory.Exists(channel)) return;
        var root = Path.Combine(channel, StagingDirectoryName);
        try
        {
            if (Directory.Exists(root))
            {
                foreach (var directory in Directory.EnumerateDirectories(root).ToArray())
                {
                    var stale = false;
                    FileStream? guard = null;
                    try
                    {
                        var guardPath = Path.Combine(directory, "lock");
                        if (File.Exists(guardPath))
                        {
                            guard = new FileStream(guardPath, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
                        }
                        stale = true;
                    }
                    catch (IOException)
                    {
                    }
                    catch (UnauthorizedAccessException)
                    {
                    }
                    finally
                    {
                        guard?.Dispose();
                    }
                    if (!stale) continue;
                    try
                    {
                        Directory.Delete(directory, true);
                    }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
                foreach (var file in Directory.EnumerateFiles(root).ToArray()) TryDelete(file);
                if (!Directory.EnumerateFileSystemEntries(root).Any()) Directory.Delete(root);
            }
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        try
        {
            // Only legacy GUID-named staging files are removed. Final PatchCue-Setup-* and
            // Dawnfold-Setup-* installer, signature, and marker files are never deleted here: a concurrent publisher may move
            // them into place between enumeration and deletion.
            foreach (var file in Directory.EnumerateFiles(channel).ToArray())
            {
                var fileName = Path.GetFileName(file);
                var stem = fileName.EndsWith(".sig", StringComparison.OrdinalIgnoreCase) ? fileName[..^4] : fileName;
                if (Guid.TryParseExact(stem, "N", out _)) TryDelete(file);
            }
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private static void TryDelete(string path)
    {
        try
        {
            File.Delete(path);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private async Task<string> ReadTextAsync(string url, int limit, CancellationToken token)
    {
        using var response = await http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead, token);
        response.EnsureSuccessStatusCode();
        if (response.Content.Headers.ContentLength is { } declared && declared > limit)
            throw new InvalidDataException("Release metadata is too large.");
        using var input = await response.Content.ReadAsStreamAsync(token);
        using var buffer = new MemoryStream();
        var chunk = new byte[16384];
        int size;
        while ((size = await input.ReadAsync(chunk, token)) > 0)
        {
            if (buffer.Length + size > limit) throw new InvalidDataException("Release metadata is too large.");
            buffer.Write(chunk, 0, size);
        }
        return Encoding.UTF8.GetString(buffer.ToArray());
    }

    private async Task FetchAsync(string url, string path, int limit, CancellationToken token)
    {
        using var response = await http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead, token);
        response.EnsureSuccessStatusCode();
        if (response.Content.Headers.ContentLength is { } declared && declared > limit)
            throw new InvalidDataException("Update is too large.");
        using var input = await response.Content.ReadAsStreamAsync(token);
        using var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None, 65536,
            FileOptions.SequentialScan);
        var buffer = new byte[65536];
        long total = 0;
        int size;
        while ((size = await input.ReadAsync(buffer, token)) > 0)
        {
            total += size;
            if (total > limit) throw new InvalidDataException("Update is too large.");
            await output.WriteAsync(buffer.AsMemory(0, size), token);
        }
        await output.FlushAsync(token);
        output.Flush(flushToDisk: true);
        if (response.Content.Headers.ContentLength is { } expected && total != expected)
            throw new IOException("Update download ended before the declared length.");
    }

    public void Install(string path)
    {
        var fullPath = Path.GetFullPath(path);
        var name = Path.GetFileName(fullPath);
        var version = ReleasePolicy.ParseFileName(name);
        if (version is null || version <= current ||
            !string.Equals(fullPath, Path.Combine(channel, name), StringComparison.OrdinalIgnoreCase))
        {
            throw new InvalidDataException("Update signature did not match.");
        }
        using var locked = new FileStream(fullPath, FileMode.Open, FileAccess.Read, FileShare.Read);
        if (!IsPublished(fullPath, name, locked))
            throw new InvalidDataException("Update signature did not match.");
        using var installer = Process.Start(
            new ProcessStartInfo(fullPath) { UseShellExecute = true, Arguments = "/SILENT /NORESTART" })
            ?? throw new InvalidOperationException("Dawnfold could not start the verified installer.");
    }

    public void Dispose() => http.Dispose();

    private sealed class StagingAttempt : IDisposable
    {
        private readonly string directoryPath;
        private readonly FileStream guard;

        public StagingAttempt(string directoryPath, FileStream guard, string name)
        {
            this.directoryPath = directoryPath;
            this.guard = guard;
            Installer = Path.Combine(directoryPath, name);
            Signature = Installer + ".sig";
            Marker = Installer + MarkerSuffix;
        }

        public string Installer { get; }
        public string Signature { get; }
        public string Marker { get; }

        public void Dispose()
        {
            guard.Dispose();
            try
            {
                if (Directory.Exists(directoryPath)) Directory.Delete(directoryPath, true);
                var parent = Path.GetDirectoryName(directoryPath);
                if (parent is not null && Directory.Exists(parent) &&
                    !Directory.EnumerateFileSystemEntries(parent).Any())
                {
                    Directory.Delete(parent);
                }
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }
}
