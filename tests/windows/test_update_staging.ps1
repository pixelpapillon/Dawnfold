[CmdletBinding()]
param([switch]$KeepTemp)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$updatesPath = Join-Path $root 'desktop/Updates.cs'
$policyPath = Join-Path $root 'desktop/ReleasePolicy.cs'
if (-not (Test-Path -LiteralPath $updatesPath) -or -not (Test-Path -LiteralPath $policyPath)) {
    throw 'Desktop update sources were not found.'
}
$dotnet = Get-Command dotnet -ErrorAction SilentlyContinue
if (-not $dotnet) {
    throw 'The .NET SDK (dotnet) is required to run the update staging tests.'
}

$temp = Join-Path ([IO.Path]::GetTempPath()) ('patchcue-update-tests-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $temp | Out-Null
try {
    Copy-Item -LiteralPath $updatesPath -Destination (Join-Path $temp 'Updates.cs')
    Copy-Item -LiteralPath $policyPath -Destination (Join-Path $temp 'ReleasePolicy.cs')

    $project = @'
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net10.0</TargetFramework>
    <ImplicitUsings>enable</ImplicitUsings>
    <Nullable>enable</Nullable>
    <AssemblyName>PatchCueUpdateTests</AssemblyName>
    <AssemblyVersion>0.2.0.0</AssemblyVersion>
    <FileVersion>0.2.0.0</FileVersion>
    <Version>0.2.0</Version>
  </PropertyGroup>
</Project>
'@

    $harness = @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using PatchCue.Desktop;

internal static class Program
{
    private const string Repo = "owner/repo";
    private const string NewName = "PatchCue-Setup-0.2.1-x64.exe";
    private const string DawnfoldName = "Dawnfold-Setup-0.3.0-x64.exe";
    private static int passed;

    private static async Task<int> Main()
    {
        var fixtures = Path.Combine(Path.GetTempPath(), "patchcue-update-fixtures-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(fixtures);
        try
        {
            RunReleasePolicyTests();
            await RunDownloadAndRetryTests(fixtures);
            await RunDawnfoldBoundaryDownloadTests(fixtures);
            await RunPublicationInterleavingTests(fixtures);
            RunFindLocalTests(fixtures);
            RunFindLocalDawnfoldBoundaryTests(fixtures);
            await RunSizeLimitTests(fixtures);
            await RunMarkerAndRetryTests(fixtures);
            RunCleanupTests(fixtures);
            RunInstallValidationTests(fixtures);
            Console.WriteLine("PASS: " + passed + " checks");
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("FAIL: " + error);
            return 1;
        }
        finally
        {
            try
            {
                if (Directory.Exists(fixtures)) Directory.Delete(fixtures, true);
            }
            catch
            {
            }
        }
    }

    private static void Check(bool condition, string label)
    {
        if (!condition) throw new Exception("Check failed: " + label);
        passed++;
        Console.WriteLine("ok - " + label);
    }

    private static async Task ExpectThrowsAsync<T>(Func<Task> action, string label) where T : Exception
    {
        try
        {
            await action();
        }
        catch (T)
        {
            passed++;
            Console.WriteLine("ok - " + label);
            return;
        }
        catch (Exception error)
        {
            throw new Exception("Check failed: " + label + " (got " + error.GetType().Name + ": " + error.Message + ")");
        }
        throw new Exception("Check failed: " + label + " (no exception)");
    }

    private static void ExpectThrows<T>(Action action, string label) where T : Exception
    {
        try
        {
            action();
        }
        catch (T)
        {
            passed++;
            Console.WriteLine("ok - " + label);
            return;
        }
        catch (Exception error)
        {
            throw new Exception("Check failed: " + label + " (got " + error.GetType().Name + ": " + error.Message + ")");
        }
        throw new Exception("Check failed: " + label + " (no exception)");
    }

    private static string NewChannel(string fixtures, string label)
    {
        var path = Path.Combine(fixtures, label + "-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(path);
        return path;
    }

    private static RSA NewKey()
    {
        var rsa = RSA.Create(2048);
        File.WriteAllBytes(Path.Combine(AppContext.BaseDirectory, "release.pub"), rsa.ExportSubjectPublicKeyInfo());
        File.WriteAllText(Path.Combine(AppContext.BaseDirectory, "release-source.txt"), Repo);
        return rsa;
    }

    private static byte[] Sign(RSA rsa, string name, byte[] payload)
    {
        var digest = Convert.ToHexString(SHA256.HashData(payload));
        var message = Encoding.UTF8.GetBytes(name + "\n" + digest);
        return rsa.SignData(message, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
    }

    private static string ApiUrl => "https://api.github.com/repos/" + Repo + "/releases/latest";

    private static string AssetUrl(string tag, string name) =>
        "https://github.com/" + Repo + "/releases/download/" + tag + "/" + name;

    private static HttpResponseMessage JsonResponse(string tag) => new HttpResponseMessage(HttpStatusCode.OK)
    {
        Content = new StringContent("{\"tag_name\":\"" + tag + "\"}", Encoding.UTF8, "application/json")
    };

    private static HttpResponseMessage BytesResponse(byte[] data) => new HttpResponseMessage(HttpStatusCode.OK)
    {
        Content = new ByteArrayContent(data)
    };

    private static void CheckNoStaging(string channel)
    {
        var staging = Path.Combine(channel, ".staging");
        Check(!Directory.Exists(staging) || !Directory.EnumerateFileSystemEntries(staging).Any(),
            "no staging files remain");
        var legacy = Directory.EnumerateFiles(channel)
            .Select(Path.GetFileName)
            .Where(name => name is not null && (Guid.TryParseExact(name, "N", out _) ||
                (name.EndsWith(".sig", StringComparison.OrdinalIgnoreCase) &&
                 Guid.TryParseExact(name[..^4], "N", out _))))
            .ToArray();
        Check(legacy.Length == 0, "no legacy temp files remain");
    }

    private static void RunReleasePolicyTests()
    {
        Check(ReleasePolicy.Parse("v0.2.1")?.ToString() == "0.2.1", "parses a canonical three-part tag");
        Check(ReleasePolicy.Parse(null) is null && ReleasePolicy.Parse("") is null, "rejects missing tags");
        var badTags = new[]
        {
            "0.2.1", "v0.2", "v0.2.1.0", "v0.2.1-rc1", "v01.2.1", "v0.2.01", "v0.2.1 ",
            "v0.2.-1", "v0.2.1+build", new string('v', 33)
        };
        foreach (var bad in badTags)
        {
            Check(ReleasePolicy.Parse(bad) is null, "rejects malformed tag: " + bad);
        }
        Check(ReleasePolicy.FileName(new Version(0, 2, 1)) == NewName, "formats the legacy installer basename below 0.3.0");
        Check(ReleasePolicy.ParseFileName(NewName)?.ToString() == "0.2.1", "parses the legacy installer basename");
        Check(ReleasePolicy.FileName(new Version(0, 2, 99)) == "PatchCue-Setup-0.2.99-x64.exe", "formats last-line legacy basename");
        Check(ReleasePolicy.ParseFileName("PatchCue-Setup-0.2.99-x64.exe")?.ToString() == "0.2.99", "parses last-line legacy basename");
        Check(ReleasePolicy.FileName(new Version(0, 3, 0)) == DawnfoldName, "formats Dawnfold-Setup-0.3.0-x64.exe at the boundary");
        Check(ReleasePolicy.ParseFileName(DawnfoldName)?.ToString() == "0.3.0", "parses Dawnfold-Setup-0.3.0-x64.exe at the boundary");
        Check(ReleasePolicy.FileName(new Version(0, 3, 1)) == "Dawnfold-Setup-0.3.1-x64.exe", "formats Dawnfold basename after 0.3.0");
        Check(ReleasePolicy.FileName(new Version(0, 10, 0)) == "Dawnfold-Setup-0.10.0-x64.exe", "formats later numeric Dawnfold basename");
        Check(ReleasePolicy.ParseFileName("Dawnfold-Setup-0.10.0-x64.exe")?.ToString() == "0.10.0", "parses later numeric Dawnfold basename");
        Check(ReleasePolicy.ParseFileName("PatchCue-Setup-0.3.0-x64.exe") is null, "rejects legacy prefix for 0.3.0");
        Check(ReleasePolicy.ParseFileName("PatchCue-Setup-0.10.0-x64.exe") is null, "rejects legacy prefix for later releases");
        Check(ReleasePolicy.ParseFileName("Dawnfold-Setup-0.2.99-x64.exe") is null, "rejects Dawnfold prefix before 0.3.0");
        Check(ReleasePolicy.ParseFileName("Dawnfold-Setup-0.2.1-x64.exe") is null, "rejects Dawnfold prefix for 0.2.1");
        Check(ReleasePolicy.ParseFileName("Dawnfold-Setup-0.3.00-x64.exe") is null, "rejects noncanonical Dawnfold basename version");
        Check(ReleasePolicy.ParseFileName("Dawnfold-Setup-0.3.0-x64.EXE") is null, "rejects wrong-case Dawnfold suffix");
        Check(ReleasePolicy.ParseFileName("PatchCue-Setup-0.2.01-x64.exe") is null, "rejects noncanonical basename version");
        Check(ReleasePolicy.ParseFileName("Other-0.2.1.exe") is null, "rejects an unrelated basename");
        Check(ReleasePolicy.ParseFileName(NewName + ".bak") is null, "rejects basename suffix tricks");
        Check(ReleasePolicy.ParseFileName(DawnfoldName + ".bak") is null, "rejects Dawnfold basename suffix tricks");
    }

    private static async Task RunDownloadAndRetryTests(string fixtures)
    {
        using var rsa = NewKey();
        var channel = NewChannel(fixtures, "retry");
        var payload = Encoding.UTF8.GetBytes("synthetic installer payload 0.2.1");
        var goodSignature = Sign(rsa, NewName, payload);
        var mode = "bad-signature";
        var handler = new StubHandler();
        handler.Responder = request =>
        {
            var url = request.RequestUri!.AbsoluteUri;
            if (url == ApiUrl) return JsonResponse("v0.2.1");
            if (url == AssetUrl("v0.2.1", NewName + ".sig"))
            {
                return BytesResponse(mode == "bad-signature"
                    ? Sign(rsa, "Other-Setup-0.2.1-x64.exe", payload)
                    : goodSignature);
            }
            if (url == AssetUrl("v0.2.1", NewName))
            {
                return mode == "interrupted"
                    ? new HttpResponseMessage(HttpStatusCode.OK) { Content = new InterruptedContent(1000) }
                    : BytesResponse(payload);
            }
            return new HttpResponseMessage(HttpStatusCode.NotFound);
        };
        using var updates = new Updates(channel, handler);
        var destination = Path.Combine(channel, NewName);

        await ExpectThrowsAsync<InvalidDataException>(
            () => updates.CheckAsync(CancellationToken.None), "mismatched signature is rejected");
        Check(updates.FindLocal() is null, "mismatched update is not discoverable");
        Check(!File.Exists(destination), "mismatched installer is not published");
        Check(!File.Exists(destination + ".sig"), "mismatched signature is not published");
        Check(!File.Exists(destination + ".ready"), "mismatched update has no publication marker");
        CheckNoStaging(channel);

        mode = "interrupted";
        await ExpectThrowsAsync<IOException>(
            () => updates.CheckAsync(CancellationToken.None), "interrupted transfer is rejected and cleaned");
        Check(updates.FindLocal() is null, "interrupted update is not discoverable");
        Check(!File.Exists(destination), "interrupted installer is not published");
        Check(!File.Exists(destination + ".sig"), "interrupted signature is not published");
        CheckNoStaging(channel);

        mode = "good";
        var installed = await updates.CheckAsync(CancellationToken.None);
        Check(installed == destination, "retry publishes the verified update");
        Check(File.ReadAllBytes(destination).SequenceEqual(payload), "published installer bytes match");
        Check(File.ReadAllBytes(destination + ".sig").SequenceEqual(goodSignature), "published signature bytes match");
        Check(File.Exists(destination + ".ready"), "verified-pair marker is written");
        Check(updates.FindLocal() == destination, "FindLocal returns the verified update");
        CheckNoStaging(channel);

        var requestsBefore = handler.Requests.Count;
        Check(await updates.CheckAsync(CancellationToken.None) == destination, "published update survives recheck");
        Check(handler.Requests.Count == requestsBefore + 1, "recheck reuses the published pair");
    }

    private static async Task RunDawnfoldBoundaryDownloadTests(string fixtures)
    {
        using var rsa = NewKey();
        var payload = Encoding.UTF8.GetBytes("synthetic installer payload 0.3.0");
        var goodSignature = Sign(rsa, DawnfoldName, payload);
        var mode = "good";
        var handler = new StubHandler();
        handler.Responder = request =>
        {
            var url = request.RequestUri!.AbsoluteUri;
            if (url == ApiUrl) return JsonResponse("v0.3.0");
            if (url == AssetUrl("v0.3.0", DawnfoldName + ".sig"))
            {
                return BytesResponse(mode == "legacy-signature"
                    ? Sign(rsa, "PatchCue-Setup-0.3.0-x64.exe", payload)
                    : goodSignature);
            }
            if (url == AssetUrl("v0.3.0", DawnfoldName)) return BytesResponse(payload);
            return new HttpResponseMessage(HttpStatusCode.NotFound);
        };
        var channel = NewChannel(fixtures, "dawnfold-download");
        using var updates = new Updates(channel, handler);
        var destination = Path.Combine(channel, DawnfoldName);

        mode = "legacy-signature";
        await ExpectThrowsAsync<InvalidDataException>(
            () => updates.CheckAsync(CancellationToken.None), "Dawnfold 0.3.0 rejects a legacy-named signature");
        Check(updates.FindLocal() is null, "cross-brand signed Dawnfold update is not discoverable");
        Check(!File.Exists(destination), "cross-brand signed Dawnfold installer is not published");
        Check(!File.Exists(destination + ".sig"), "cross-brand signed Dawnfold signature is not published");
        CheckNoStaging(channel);

        mode = "good";
        var installed = await updates.CheckAsync(CancellationToken.None);
        Check(installed == destination, "downloads and publishes Dawnfold-Setup-0.3.0-x64.exe for tag v0.3.0");
        Check(handler.Requests.Contains(AssetUrl("v0.3.0", DawnfoldName)),
            "requests the Dawnfold installer asset for 0.3.0");
        Check(handler.Requests.Contains(AssetUrl("v0.3.0", DawnfoldName + ".sig")),
            "requests the Dawnfold signature asset for 0.3.0");
        Check(!handler.Requests.Any(url => url.Contains("PatchCue-Setup-0.3.0-x64.exe")),
            "never requests the legacy basename for 0.3.0");
        Check(File.ReadAllBytes(destination).SequenceEqual(payload), "published Dawnfold installer bytes match");
        Check(File.ReadAllBytes(destination + ".sig").SequenceEqual(goodSignature), "published Dawnfold signature bytes match");
        Check(File.Exists(destination + ".ready"), "Dawnfold verified-pair marker is written");
        Check(updates.FindLocal() == destination, "FindLocal discovers the verified Dawnfold 0.3.0 update");
        CheckNoStaging(channel);
    }

    private static void RunFindLocalTests(string fixtures)
    {
        using var rsa = NewKey();
        var channel = NewChannel(fixtures, "find");
        byte[] Payload(string text) => Encoding.UTF8.GetBytes(text);
        void Place(string fileName, byte[] payload, string? signedName = null)
        {
            File.WriteAllBytes(Path.Combine(channel, fileName), payload);
            File.WriteAllBytes(Path.Combine(channel, fileName + ".sig"), Sign(rsa, signedName ?? fileName, payload));
        }
        using var updates = new Updates(channel, new StubHandler());

        Place("PatchCue-Setup-0.2.0-x64.exe", Payload("old"));
        Check(updates.FindLocal() is null, "FindLocal ignores versions not newer than current");

        Place("PatchCue-Setup-0.2.01-x64.exe", Payload("noncanonical"));
        Check(updates.FindLocal() is null, "FindLocal ignores noncanonical basenames");

        Place(NewName, Payload("new"), "Another-Setup-0.2.1-x64.exe");
        Check(updates.FindLocal() is null, "FindLocal rejects a signature bound to another basename");

        Place(NewName, Payload("new"));
        var expected = Path.Combine(channel, NewName);
        Check(updates.FindLocal() == expected, "FindLocal returns the exact expected basename");

        File.WriteAllBytes(expected, Payload("tampered"));
        Check(updates.FindLocal() is null, "FindLocal rejects mismatched installer bytes");

        Place(NewName, Payload("new"));
        File.WriteAllBytes(expected + ".sig", new byte[1025]);
        Check(updates.FindLocal() is null, "FindLocal rejects oversized signatures");

        Place(NewName, Payload("new"));
        Place("PatchCue-Setup-0.2.2-x64.exe", Payload("newer"));
        Check(updates.FindLocal() == Path.Combine(channel, "PatchCue-Setup-0.2.2-x64.exe"),
            "FindLocal selects the highest verified version");

        var higherInvalid = "PatchCue-Setup-0.2.3-x64.exe";
        Place(higherInvalid, Payload("newest"));
        File.WriteAllBytes(Path.Combine(channel, higherInvalid + ".sig"), new byte[1025]);
        Check(updates.FindLocal() == Path.Combine(channel, "PatchCue-Setup-0.2.2-x64.exe"),
            "FindLocal skips an invalid highest version and selects the next verified one");

        var keyPath = Path.Combine(AppContext.BaseDirectory, "release.pub");
        var originalKey = File.ReadAllBytes(keyPath);
        try
        {
            File.WriteAllBytes(keyPath, new byte[16 * 1024 + 1]);
            Check(updates.FindLocal() is null, "FindLocal rejects an oversized public key");
        }
        finally
        {
            File.WriteAllBytes(keyPath, originalKey);
        }
        Check(updates.FindLocal() == Path.Combine(channel, "PatchCue-Setup-0.2.2-x64.exe"),
            "FindLocal recovers after the public key is restored");
    }

    private static void RunFindLocalDawnfoldBoundaryTests(string fixtures)
    {
        using var rsa = NewKey();
        byte[] Payload(string text) => Encoding.UTF8.GetBytes(text);
        void Place(string channel, string fileName, byte[] payload, string? signedName = null)
        {
            File.WriteAllBytes(Path.Combine(channel, fileName), payload);
            File.WriteAllBytes(Path.Combine(channel, fileName + ".sig"), Sign(rsa, signedName ?? fileName, payload));
        }

        var accepted = NewChannel(fixtures, "find-dawnfold");
        Place(accepted, DawnfoldName, Payload("0.3.0"));
        using (var updates = new Updates(accepted, new StubHandler()))
        {
            Check(updates.FindLocal() == Path.Combine(accepted, DawnfoldName),
                "FindLocal discovers a verified Dawnfold-Setup-0.3.0-x64.exe");
        }

        var legacyPrefixAt030 = NewChannel(fixtures, "find-legacy-030");
        Place(legacyPrefixAt030, "PatchCue-Setup-0.3.0-x64.exe", Payload("wrong-brand-030"));
        using (var updates = new Updates(legacyPrefixAt030, new StubHandler()))
        {
            Check(updates.FindLocal() is null, "FindLocal rejects PatchCue-Setup-0.3.0-x64.exe even when signed");
        }

        var dawnfoldPrefixBefore030 = NewChannel(fixtures, "find-dawnfold-0299");
        Place(dawnfoldPrefixBefore030, "Dawnfold-Setup-0.2.99-x64.exe", Payload("wrong-brand-0299"));
        using (var updates = new Updates(dawnfoldPrefixBefore030, new StubHandler()))
        {
            Check(updates.FindLocal() is null, "FindLocal rejects Dawnfold-Setup-0.2.99-x64.exe even when signed");
        }

        var ordered = NewChannel(fixtures, "find-boundary-order");
        Place(ordered, "PatchCue-Setup-0.2.99-x64.exe", Payload("0.2.99"));
        Place(ordered, DawnfoldName, Payload("0.3.0"));
        using (var updates = new Updates(ordered, new StubHandler()))
        {
            Check(updates.FindLocal() == Path.Combine(ordered, DawnfoldName),
                "FindLocal prefers Dawnfold 0.3.0 over legacy-named 0.2.99");
        }

        var skipsWrongBrand = NewChannel(fixtures, "find-skip-wrong-brand");
        Place(skipsWrongBrand, "PatchCue-Setup-0.2.99-x64.exe", Payload("0.2.99"));
        Place(skipsWrongBrand, "PatchCue-Setup-0.3.0-x64.exe", Payload("wrong-brand-030"));
        using (var updates = new Updates(skipsWrongBrand, new StubHandler()))
        {
            Check(updates.FindLocal() == Path.Combine(skipsWrongBrand, "PatchCue-Setup-0.2.99-x64.exe"),
                "FindLocal skips wrong-brand 0.3.0 and keeps valid legacy 0.2.99");
        }

        var crossSignature = NewChannel(fixtures, "find-dawnfold-cross-signature");
        var crossPayload = Payload("dawnfold-cross-signature");
        File.WriteAllBytes(Path.Combine(crossSignature, DawnfoldName), crossPayload);
        File.WriteAllBytes(Path.Combine(crossSignature, DawnfoldName + ".sig"),
            Sign(rsa, "PatchCue-Setup-0.3.0-x64.exe", crossPayload));
        using (var updates = new Updates(crossSignature, new StubHandler()))
        {
            Check(updates.FindLocal() is null,
                "FindLocal rejects Dawnfold-Setup-0.3.0 signed as PatchCue-Setup-0.3.0");
        }

        var missingSignature = NewChannel(fixtures, "find-dawnfold-missing-signature");
        File.WriteAllBytes(Path.Combine(missingSignature, DawnfoldName), Payload("dawnfold-no-sig"));
        using (var updates = new Updates(missingSignature, new StubHandler()))
        {
            Check(updates.FindLocal() is null, "FindLocal rejects Dawnfold-Setup-0.3.0 without a .sig file");
        }

        var tamperedHigher = NewChannel(fixtures, "find-dawnfold-tampered-higher");
        Place(tamperedHigher, DawnfoldName, Payload("0.3.0"));
        Place(tamperedHigher, "Dawnfold-Setup-0.4.0-x64.exe", Payload("0.4.0"));
        var higherPath = Path.Combine(tamperedHigher, "Dawnfold-Setup-0.4.0-x64.exe");
        var higherBytes = File.ReadAllBytes(higherPath);
        higherBytes[0] ^= 0x40;
        File.WriteAllBytes(higherPath, higherBytes);
        using (var updates = new Updates(tamperedHigher, new StubHandler()))
        {
            Check(updates.FindLocal() == Path.Combine(tamperedHigher, DawnfoldName),
                "FindLocal skips tampered Dawnfold 0.4.0 and returns verified 0.3.0");
        }
    }

    private static async Task RunSizeLimitTests(string fixtures)
    {
        using var rsa = NewKey();
        var channel = NewChannel(fixtures, "limits");
        var payload = Encoding.UTF8.GetBytes("small installer");
        var goodSignature = Sign(rsa, NewName, payload);
        var mode = "sig-stream";
        var handler = new StubHandler();
        handler.Responder = request =>
        {
            var url = request.RequestUri!.AbsoluteUri;
            if (url == ApiUrl)
            {
                if (mode == "metadata-stream")
                    return new HttpResponseMessage(HttpStatusCode.OK) { Content = new StreamingContent(256 * 1024 + 1, null) };
                if (mode == "metadata-length")
                    return new HttpResponseMessage(HttpStatusCode.OK) { Content = new StreamingContent(1, 256 * 1024 + 1) };
                return JsonResponse("v0.2.1");
            }
            if (url == AssetUrl("v0.2.1", NewName + ".sig"))
            {
                if (mode == "sig-stream")
                    return new HttpResponseMessage(HttpStatusCode.OK) { Content = new StreamingContent(1025, null) };
                if (mode == "sig-length")
                    return new HttpResponseMessage(HttpStatusCode.OK) { Content = new StreamingContent(1, 1025) };
                return BytesResponse(goodSignature);
            }
            if (url == AssetUrl("v0.2.1", NewName))
            {
                if (mode == "installer-length")
                    return new HttpResponseMessage(HttpStatusCode.OK)
                    {
                        Content = new StreamingContent(1, 120L * 1024 * 1024 + 1)
                    };
                return BytesResponse(payload);
            }
            return new HttpResponseMessage(HttpStatusCode.NotFound);
        };
        using var updates = new Updates(channel, handler);
        var destination = Path.Combine(channel, NewName);

        await ExpectThrowsAsync<InvalidDataException>(
            () => updates.CheckAsync(CancellationToken.None), "streamed signature above 1024 bytes is rejected");
        Check(!File.Exists(destination), "streamed oversized signature publishes nothing");
        CheckNoStaging(channel);

        mode = "sig-length";
        await ExpectThrowsAsync<InvalidDataException>(
            () => updates.CheckAsync(CancellationToken.None), "declared oversized signature is rejected");
        Check(!File.Exists(destination), "declared oversized signature publishes nothing");
        CheckNoStaging(channel);

        mode = "metadata-stream";
        await ExpectThrowsAsync<InvalidDataException>(
            () => updates.CheckAsync(CancellationToken.None), "streamed release metadata above 256 KiB is rejected");
        Check(!File.Exists(destination), "oversized streamed metadata publishes nothing");
        CheckNoStaging(channel);

        mode = "metadata-length";
        await ExpectThrowsAsync<InvalidDataException>(
            () => updates.CheckAsync(CancellationToken.None), "declared oversized release metadata is rejected");
        Check(!File.Exists(destination), "oversized declared metadata publishes nothing");
        CheckNoStaging(channel);

        mode = "installer-length";
        await ExpectThrowsAsync<InvalidDataException>(
            () => updates.CheckAsync(CancellationToken.None), "installer declared above 120 MiB is rejected");
        Check(!File.Exists(destination), "oversized installer publishes nothing");
        CheckNoStaging(channel);

        mode = "good";
        Check(await updates.CheckAsync(CancellationToken.None) == destination, "retry after size failures succeeds");
        CheckNoStaging(channel);
    }

    private static async Task RunMarkerAndRetryTests(string fixtures)
    {
        using var rsa = NewKey();
        var channel = NewChannel(fixtures, "marker");
        var payload = Encoding.UTF8.GetBytes("marker payload");
        var goodSignature = Sign(rsa, NewName, payload);
        var handler = new StubHandler();
        handler.Responder = request =>
        {
            var url = request.RequestUri!.AbsoluteUri;
            if (url == ApiUrl) return JsonResponse("v0.2.1");
            if (url == AssetUrl("v0.2.1", NewName + ".sig")) return BytesResponse(goodSignature);
            if (url == AssetUrl("v0.2.1", NewName)) return BytesResponse(payload);
            return new HttpResponseMessage(HttpStatusCode.NotFound);
        };
        using var updates = new Updates(channel, handler);
        var destination = Path.Combine(channel, NewName);
        var marker = destination + ".ready";

        Check(await updates.CheckAsync(CancellationToken.None) == destination, "initial publication succeeds");
        File.WriteAllBytes(marker, new byte[513]);
        Check(updates.FindLocal() is null, "oversized publication marker invalidates the pair");
        Check(await updates.CheckAsync(CancellationToken.None) == destination, "retry repairs the oversized marker");
        Check(File.Exists(marker) && new FileInfo(marker).Length <= 512, "oversized marker is replaced");

        File.WriteAllText(marker, "stale marker\n");
        Check(updates.FindLocal() is null, "mismatched publication marker invalidates the pair");
        Check(await updates.CheckAsync(CancellationToken.None) == destination, "retry repairs the mismatched marker");
        Check(File.Exists(marker) && !File.ReadAllText(marker).Contains("stale"), "marker is rewritten after retry");
        Check(updates.FindLocal() == destination, "FindLocal accepts the repaired pair");

        using (var held = new FileStream(marker, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
        {
            Check(updates.FindLocal() is null, "an unreadable publication marker makes the pair unusable without throwing");
        }
        Check(updates.FindLocal() == destination, "FindLocal recovers once the publication marker is readable");

        File.Delete(marker);
        File.WriteAllBytes(destination + ".sig", Sign(rsa, "different.exe", payload));
        Check(updates.FindLocal() is null, "mismatched pair without marker is rejected");
        Check(await updates.CheckAsync(CancellationToken.None) == destination, "retry replaces the mismatched pair");
        Check(updates.FindLocal() == destination, "repaired mismatched pair is discoverable");
        CheckNoStaging(channel);

        File.Delete(marker);
        Check(updates.FindLocal() == destination, "verified pair without marker remains usable");
        Check(await updates.CheckAsync(CancellationToken.None) == destination, "CheckAsync heals a missing marker");
        Check(File.Exists(marker), "missing marker is recreated");
        Check(updates.FindLocal() == destination, "healed pair stays discoverable");
        CheckNoStaging(channel);
    }

    private static async Task RunPublicationInterleavingTests(string fixtures)
    {
        using var rsa = NewKey();
        var channel = NewChannel(fixtures, "interleave");
        var payload = Encoding.UTF8.GetBytes("interleaved publication payload");
        var signature = Sign(rsa, NewName, payload);
        var destination = Path.Combine(channel, NewName);
        using var updates = new Updates(channel, new StubHandler());

        // Models a publisher that exposes its signature before the installer (as 0.2.0 did).
        // Cleanup run by FindLocal between those two renames must not delete the fresh signature.
        File.WriteAllBytes(destination + ".sig", signature);
        Check(updates.FindLocal() is null, "FindLocal ignores a signature without an installer");
        Check(File.Exists(destination + ".sig"), "cleanup preserves a published signature awaiting its installer");
        File.WriteAllBytes(destination, payload);
        Check(updates.FindLocal() == destination, "signature preserved by cleanup still forms a verified pair");

        var markerChannel = NewChannel(fixtures, "interleave-marker");
        var markerOnly = Path.Combine(markerChannel, NewName + ".ready");
        File.WriteAllText(markerOnly, "fresh marker\n");
        using (var markerUpdates = new Updates(markerChannel, new StubHandler()))
        {
            Check(markerUpdates.FindLocal() is null, "FindLocal ignores a marker without an installer");
            Check(File.Exists(markerOnly), "cleanup preserves a freshly published marker");
        }

        // Run cleanup via FindLocal continuously while a real publication moves files into place.
        var concurrentChannel = NewChannel(fixtures, "concurrent");
        var concurrentDestination = Path.Combine(concurrentChannel, NewName);
        var handler = new StubHandler();
        handler.Responder = request =>
        {
            var url = request.RequestUri!.AbsoluteUri;
            if (url == ApiUrl) return JsonResponse("v0.2.1");
            if (url == AssetUrl("v0.2.1", NewName + ".sig")) return BytesResponse(signature);
            if (url == AssetUrl("v0.2.1", NewName)) return BytesResponse(payload);
            return new HttpResponseMessage(HttpStatusCode.NotFound);
        };
        using var publisher = new Updates(concurrentChannel, handler);
        using var observer = new Updates(concurrentChannel, new StubHandler());
        var observerErrors = 0;
        using var stop = new CancellationTokenSource();
        var observerTask = Task.Run(() =>
        {
            while (!stop.IsCancellationRequested)
            {
                try
                {
                    observer.FindLocal();
                }
                catch
                {
                    Interlocked.Increment(ref observerErrors);
                }
            }
        });
        try
        {
            Check(await publisher.CheckAsync(CancellationToken.None) == concurrentDestination,
                "concurrent cleanup does not disturb publication");
            Check(File.Exists(concurrentDestination + ".sig"), "published signature survives concurrent cleanup");
            Check(File.Exists(concurrentDestination + ".ready"), "published marker survives concurrent cleanup");
        }
        finally
        {
            stop.Cancel();
            await observerTask;
        }
        Check(observerErrors == 0, "concurrent FindLocal calls do not throw while publication runs");
        Check(publisher.FindLocal() == concurrentDestination, "published pair remains discoverable after concurrent cleanup");
        CheckNoStaging(concurrentChannel);
    }

    private static void RunCleanupTests(string fixtures)
    {
        using var rsa = NewKey();
        var channel = NewChannel(fixtures, "cleanup");
        var payload = Encoding.UTF8.GetBytes("cleanup");
        var legacy = Guid.NewGuid().ToString("N");
        File.WriteAllBytes(Path.Combine(channel, legacy), payload);
        File.WriteAllBytes(Path.Combine(channel, legacy + ".sig"), payload);
        var stagingRoot = Path.Combine(channel, ".staging");
        var staleDir = Path.Combine(stagingRoot, Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(staleDir);
        File.WriteAllText(Path.Combine(staleDir, "lock"), "");
        File.WriteAllBytes(Path.Combine(staleDir, NewName), payload);
        File.WriteAllBytes(Path.Combine(staleDir, NewName + ".sig"), payload);
        using var updates = new Updates(channel, new StubHandler());

        Check(updates.FindLocal() is null, "FindLocal cleans interrupted transfers");
        Check(!File.Exists(Path.Combine(channel, legacy)) && !File.Exists(Path.Combine(channel, legacy + ".sig")),
            "legacy interrupted staging files are removed");
        Check(!Directory.Exists(staleDir), "unlocked interrupted staging directory is removed");
        Check(!Directory.Exists(stagingRoot) || !Directory.EnumerateFileSystemEntries(stagingRoot).Any(),
            "empty staging root is removed");

        var activeDir = Path.Combine(stagingRoot, Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(activeDir);
        var guardPath = Path.Combine(activeDir, "lock");
        using (var guard = new FileStream(guardPath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
        {
            File.WriteAllBytes(Path.Combine(activeDir, NewName), payload);
            Check(updates.FindLocal() is null, "FindLocal tolerates an active staging attempt");
            Check(Directory.Exists(activeDir) && File.Exists(guardPath), "active staging attempt is preserved");
        }
        Check(updates.FindLocal() is null, "FindLocal still works after lock release");
        Check(!Directory.Exists(activeDir), "stale staging directory is removed once unlocked");
    }

    private static void RunInstallValidationTests(string fixtures)
    {
        using var rsa = NewKey();
        var channel = NewChannel(fixtures, "install");
        var payload = Encoding.UTF8.GetBytes("installer");
        var canonical = NewName;
        var canonicalPath = Path.Combine(channel, canonical);
        File.WriteAllBytes(canonicalPath, payload);
        File.WriteAllBytes(canonicalPath + ".sig", Sign(rsa, canonical, payload));
        using var updates = new Updates(channel, new StubHandler());

        var oldName = "PatchCue-Setup-0.2.0-x64.exe";
        var oldPath = Path.Combine(channel, oldName);
        File.WriteAllBytes(oldPath, payload);
        File.WriteAllBytes(oldPath + ".sig", Sign(rsa, oldName, payload));
        ExpectThrows<InvalidDataException>(() => updates.Install(oldPath),
            "Install refuses versions not newer than current");

        var arbitraryName = "helper.exe";
        var arbitraryPath = Path.Combine(channel, arbitraryName);
        File.WriteAllBytes(arbitraryPath, payload);
        File.WriteAllBytes(arbitraryPath + ".sig", Sign(rsa, arbitraryName, payload));
        ExpectThrows<InvalidDataException>(() => updates.Install(arbitraryPath),
            "Install refuses an unexpected basename");

        var outside = NewChannel(fixtures, "outside");
        var outsidePath = Path.Combine(outside, canonical);
        File.WriteAllBytes(outsidePath, payload);
        File.WriteAllBytes(outsidePath + ".sig", Sign(rsa, canonical, payload));
        ExpectThrows<InvalidDataException>(() => updates.Install(outsidePath),
            "Install refuses a path outside the release channel");

        File.WriteAllText(canonicalPath + ".ready", "stale marker\n");
        ExpectThrows<InvalidDataException>(() => updates.Install(canonicalPath),
            "Install refuses a mismatched publication marker");

        var mismatchChannel = NewChannel(fixtures, "install-mismatch");
        var mismatchPath = Path.Combine(mismatchChannel, canonical);
        File.WriteAllBytes(mismatchPath, payload);
        File.WriteAllBytes(mismatchPath + ".sig",
            Sign(rsa, canonical, Encoding.UTF8.GetBytes("different payload")));
        using var mismatchUpdates = new Updates(mismatchChannel, new StubHandler());
        ExpectThrows<InvalidDataException>(() => mismatchUpdates.Install(mismatchPath),
            "Install refuses a mismatched signature");

        var legacyPrefixAt030 = NewChannel(fixtures, "install-legacy-030");
        var legacyName = "PatchCue-Setup-0.3.0-x64.exe";
        var legacyPath = Path.Combine(legacyPrefixAt030, legacyName);
        File.WriteAllBytes(legacyPath, payload);
        File.WriteAllBytes(legacyPath + ".sig", Sign(rsa, legacyName, payload));
        using (var legacyUpdates = new Updates(legacyPrefixAt030, new StubHandler()))
        {
            ExpectThrows<InvalidDataException>(() => legacyUpdates.Install(legacyPath),
                "Install refuses PatchCue-Setup-0.3.0-x64.exe even with a matching signature");
        }

        var dawnfoldChannel = NewChannel(fixtures, "install-dawnfold-legacy-signature");
        var dawnfoldPath = Path.Combine(dawnfoldChannel, DawnfoldName);
        File.WriteAllBytes(dawnfoldPath, payload);
        File.WriteAllBytes(dawnfoldPath + ".sig", Sign(rsa, "PatchCue-Setup-0.3.0-x64.exe", payload));
        using (var dawnfoldUpdates = new Updates(dawnfoldChannel, new StubHandler()))
        {
            ExpectThrows<InvalidDataException>(() => dawnfoldUpdates.Install(dawnfoldPath),
                "Install refuses Dawnfold-Setup-0.3.0 signed as PatchCue-Setup-0.3.0");
        }
    }
}

internal sealed class StubHandler : HttpMessageHandler
{
    public Func<HttpRequestMessage, HttpResponseMessage>? Responder { get; set; }
    public List<string> Requests { get; } = new List<string>();

    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        Requests.Add(request.RequestUri!.AbsoluteUri);
        if (Responder is null) return Task.FromResult(new HttpResponseMessage(HttpStatusCode.NotFound));
        return Task.FromResult(Responder(request));
    }
}

internal sealed class StreamingContent : HttpContent
{
    private readonly int bytes;
    private readonly long? declaredLength;

    public StreamingContent(int bytes, long? declaredLength)
    {
        this.bytes = bytes;
        this.declaredLength = declaredLength;
        if (declaredLength.HasValue) Headers.ContentLength = declaredLength.Value;
    }

    protected override bool TryComputeLength(out long length)
    {
        if (declaredLength.HasValue)
        {
            length = declaredLength.Value;
            return true;
        }
        length = 0;
        return false;
    }

    protected override async Task SerializeToStreamAsync(Stream stream, TransportContext? context)
    {
        var buffer = new byte[Math.Max(1, Math.Min(bytes, 4096))];
        for (var i = 0; i < buffer.Length; i++) buffer[i] = (byte)'x';
        var remaining = bytes;
        while (remaining > 0)
        {
            var count = Math.Min(buffer.Length, remaining);
            await stream.WriteAsync(buffer, 0, count).ConfigureAwait(false);
            remaining -= count;
        }
    }

    protected override Task SerializeToStreamAsync(Stream stream, TransportContext? context,
        CancellationToken cancellationToken) => SerializeToStreamAsync(stream, context);
}

internal sealed class InterruptedContent : HttpContent
{
    private readonly int bytesBeforeFailure;

    public InterruptedContent(int bytesBeforeFailure)
    {
        this.bytesBeforeFailure = bytesBeforeFailure;
    }

    protected override bool TryComputeLength(out long length)
    {
        length = 0;
        return false;
    }

    protected override Task<Stream> CreateContentReadStreamAsync() =>
        Task.FromResult<Stream>(new InterruptedStream(bytesBeforeFailure));

    protected override Task<Stream> CreateContentReadStreamAsync(CancellationToken cancellationToken) =>
        Task.FromResult<Stream>(new InterruptedStream(bytesBeforeFailure));

    protected override Task SerializeToStreamAsync(Stream stream, TransportContext? context) =>
        Task.FromException(new IOException("synthetic transfer interruption"));
}

internal sealed class InterruptedStream : Stream
{
    private int remaining;

    public InterruptedStream(int bytesBeforeFailure)
    {
        remaining = bytesBeforeFailure;
    }

    public override bool CanRead => true;
    public override bool CanSeek => false;
    public override bool CanWrite => false;
    public override long Length => throw new NotSupportedException();
    public override long Position
    {
        get => throw new NotSupportedException();
        set => throw new NotSupportedException();
    }

    public override void Flush()
    {
    }

    public override int Read(byte[] buffer, int offset, int count)
    {
        if (remaining <= 0) throw new IOException("synthetic transfer interruption");
        var take = Math.Min(count, remaining);
        remaining -= take;
        for (var i = 0; i < take; i++) buffer[offset + i] = (byte)'z';
        return take;
    }

    public override ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken cancellationToken = default)
    {
        if (remaining <= 0)
            return ValueTask.FromException<int>(new IOException("synthetic transfer interruption"));
        var take = Math.Min(buffer.Length, remaining);
        remaining -= take;
        buffer.Span.Slice(0, take).Fill((byte)'z');
        return ValueTask.FromResult(take);
    }

    public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
    public override void SetLength(long value) => throw new NotSupportedException();
    public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();
}
'@

    $utf8 = [System.Text.UTF8Encoding]::new($false)
    [IO.File]::WriteAllText((Join-Path $temp 'Harness.csproj'), $project, $utf8)
    [IO.File]::WriteAllText((Join-Path $temp 'Harness.cs'), $harness, $utf8)

    & $dotnet.Source run --project (Join-Path $temp 'Harness.csproj') --configuration Release
    if ($LASTEXITCODE -ne 0) {
        throw "Update staging tests failed with exit code $LASTEXITCODE."
    }
    Write-Host 'Update staging tests passed.'
}
finally {
    if (-not $KeepTemp -and (Test-Path -LiteralPath $temp)) {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
