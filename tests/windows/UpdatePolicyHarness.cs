using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using PatchCue.Desktop;

[assembly: AssemblyVersion("0.2.0.0")]
[assembly: AssemblyFileVersion("0.2.0.0")]
[assembly: AssemblyInformationalVersion("0.2.0")]

/// <summary>
/// Offline acceptance harness for desktop/ReleasePolicy.cs and desktop/Updates.cs.
///
/// The harness is compiled together with those two source files and carries
/// assembly version 0.2.0.0, which simulates the installed 0.2.0 application.
/// Every scenario uses fresh, disposable RSA keys generated in memory and
/// synthetic non-executable payload files under a temporary directory. It
/// never downloads anything, never reads a real release key or user release
/// channel, and never reaches Process.Start (Install is only called with
/// inputs that fail verification first).
/// </summary>
internal static class UpdatePolicyHarness
{
    private const string SimulatedCurrentVersion = "0.2.0.0";
    private const int MaxArtifactBytes = 120 * 1024 * 1024;
    private const string SetupName = "PatchCue-Setup-0.2.1-x64.exe";
    private const string Dawnfold030Name = "Dawnfold-Setup-0.3.0-x64.exe";

    private static readonly string BaseDirectory = AppContext.BaseDirectory;
    private static readonly string PublicKeyPath = Path.Combine(BaseDirectory, "release.pub");
    private static readonly string RepositoryPath = Path.Combine(BaseDirectory, "release-source.txt");

    private static readonly List<string> FailedChecks = new List<string>();
    private static RSA _trustedKey = null!;
    private static RSA _otherKey = null!;
    private static string _workRoot = string.Empty;
    private static int _channelSequence;
    private static int _total;
    private static int _passed;
    private static int _failed;

    private static int Main(string[] args)
    {
        string? requestedWorkRoot = null;
        for (var index = 0; index < args.Length; index++)
        {
            if (args[index] == "--work-root" && index + 1 < args.Length && requestedWorkRoot is null)
            {
                requestedWorkRoot = args[++index];
                continue;
            }

            Console.Error.WriteLine("Usage: UpdatePolicyHarness [--work-root DIR]");
            return 2;
        }

        var tempRoot = Path.GetFullPath(Path.GetTempPath());
        if (!tempRoot.EndsWith(Path.DirectorySeparatorChar.ToString(), StringComparison.Ordinal))
        {
            tempRoot += Path.DirectorySeparatorChar;
        }

        var baseFull = Path.GetFullPath(BaseDirectory);
        if (!baseFull.StartsWith(tempRoot, StringComparison.OrdinalIgnoreCase))
        {
            Console.Error.WriteLine("Refusing to run: harness base directory is not under the temp directory: " + baseFull);
            return 2;
        }

        var ownsWorkRoot = requestedWorkRoot is null;
        _workRoot = ownsWorkRoot
            ? Path.Combine(tempRoot, "patchcue-u03-" + Guid.NewGuid().ToString("N"))
            : Path.GetFullPath(requestedWorkRoot!);
        if (!_workRoot.StartsWith(tempRoot, StringComparison.OrdinalIgnoreCase))
        {
            Console.Error.WriteLine("Refusing to run: work root is not under the temp directory: " + _workRoot);
            return 2;
        }

        Directory.CreateDirectory(_workRoot);

        try
        {
            // Safety: the disposable build output must not contain a release source,
            // otherwise CheckAsync would attempt a GitHub download.
            File.Delete(RepositoryPath);
            File.Delete(PublicKeyPath);

            var assemblyVersion = typeof(UpdatePolicyHarness).Assembly.GetName().Version?.ToString();
            Console.WriteLine("INFO harness-assembly-version " + assemblyVersion);
            Console.WriteLine("INFO simulated-installed-version " + SimulatedCurrentVersion);
            if (!string.Equals(assemblyVersion, SimulatedCurrentVersion, StringComparison.Ordinal))
            {
                Console.Error.WriteLine("Harness assembly version is " + assemblyVersion + "; expected " + SimulatedCurrentVersion + ".");
                return 2;
            }

            using var trusted = RSA.Create(2048);
            using var other = RSA.Create(2048);
            _trustedKey = trusted;
            _otherKey = other;

            RunAll();

            Console.WriteLine("SUMMARY total=" + _total + " passed=" + _passed + " failed=" + _failed);
            if (_failed > 0)
            {
                Console.WriteLine("FAILED " + string.Join(",", FailedChecks));
                return 1;
            }

            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("HARNESS ERROR " + error.GetType().Name + ": " + error.Message);
            return 2;
        }
        finally
        {
            try
            {
                File.Delete(PublicKeyPath);
                File.Delete(RepositoryPath);
            }
            catch
            {
                // Best-effort cleanup of the disposable build output.
            }

            if (ownsWorkRoot)
            {
                try
                {
                    if (Directory.Exists(_workRoot)) Directory.Delete(_workRoot, true);
                }
                catch
                {
                    // Best-effort cleanup; the directory lives under the temp directory.
                }
            }
        }
    }

    private static void RunAll()
    {
        Run("policy-accepts-canonical-stable-tags",
            "ReleasePolicy.Parse accepts canonical stable vX.Y.Z tags",
            PolicyAcceptsCanonicalStableTags);
        Run("policy-rejects-nonstable-or-noncanonical-tags",
            "ReleasePolicy.Parse rejects prerelease, four-part, prefixed and noncanonical tags",
            PolicyRejectsNonStableOrNonCanonicalTags);
        Run("policy-filename-uses-patchcue-before-0.3.0",
            "ReleasePolicy.FileName and ParseFileName use PatchCue-Setup- names below 0.3.0",
            PolicyFileNameUsesPatchCueBefore030);
        Run("policy-filename-uses-dawnfold-from-0.3.0",
            "ReleasePolicy.FileName and ParseFileName use Dawnfold-Setup- names from 0.3.0 onward",
            PolicyFileNameUsesDawnfoldFrom030);
        Run("policy-filename-rejects-wrong-brand-names",
            "ReleasePolicy.ParseFileName accepts exactly one canonical basename per version",
            PolicyFileNameRejectsWrongBrandNames);

        Run("update-accepts-signed-newer-stable",
            "FindLocal accepts a validly signed stable 0.2.1 artifact on simulated 0.2.0",
            UpdateAcceptsSignedNewerStable);
        Run("update-accepts-signed-dawnfold-0.3.0",
            "FindLocal accepts Dawnfold-Setup-0.3.0-x64.exe on simulated 0.2.0",
            UpdateAcceptsSignedDawnfold030);
        Run("update-discovers-both-basename-families",
            "FindLocal discovers legacy and Dawnfold basenames and picks the higher version",
            UpdateDiscoversLegacyAndDawnfoldNamesAndSelectsHigher);
        Run("update-rejects-wrong-brand-basenames",
            "FindLocal rejects signed basenames whose prefix does not match the version boundary",
            UpdateRejectsWrongBrandNamesEvenWhenSigned);
        Run("update-skips-wrong-brand-0.3.0-and-finds-legacy",
            "FindLocal skips PatchCue-Setup-0.3.0-x64.exe and finds valid 0.2.1",
            UpdateSkipsWrongBrand030AndFindsLegacy);
        Run("update-rejects-dawnfold-signature-bound-to-legacy-name",
            "FindLocal rejects Dawnfold-Setup-0.3.0 signed as PatchCue-Setup-0.3.0",
            UpdateRejectsDawnfoldSignatureBoundToLegacyName);
        Run("update-rejects-dawnfold-0.3.0-missing-signature",
            "FindLocal rejects Dawnfold-Setup-0.3.0-x64.exe without its .sig",
            UpdateRejectsDawnfold030MissingSignature);
        Run("update-rejects-tampered-dawnfold-0.3.0-payload",
            "FindLocal rejects a tampered Dawnfold-Setup-0.3.0-x64.exe payload",
            UpdateRejectsTamperedDawnfold030Payload);
        Run("update-skips-tampered-higher-dawnfold-and-accepts-0.3.0",
            "FindLocal skips a tampered 0.4.0 Dawnfold artifact and accepts valid 0.3.0",
            UpdateSkipsInvalidHigherDawnfoldAndAccepts030);
        Run("update-rejects-current-version",
            "FindLocal rejects a validly signed artifact at the current version",
            UpdateRejectsCurrentVersion);
        Run("update-rejects-lower-versions",
            "FindLocal rejects validly signed artifacts older than the current version",
            UpdateRejectsLowerVersions);
        Run("update-compares-version-parts-numerically",
            "FindLocal orders versions numerically (0.10.0 wins over 0.2.10 and 0.2.9)",
            UpdateComparesVersionPartsNumerically);
        Run("update-ignores-prerelease-and-four-part-names",
            "FindLocal ignores prerelease and four-part version file names even when signed",
            UpdateIgnoresPrereleaseAndFourPartNames);
        Run("update-ignores-noncanonical-file-names",
            "FindLocal ignores noncanonical file names even when signed",
            UpdateIgnoresNoncanonicalFileNames);
        Run("update-rejects-non-x64-architecture",
            "FindLocal ignores signed arm64, x86 and amd64 artifacts",
            UpdateRejectsNonX64Architecture);
        Run("update-rejects-architecture-signature-mismatch",
            "FindLocal rejects an x64 artifact whose signature is bound to an arm64 name",
            UpdateRejectsArchitectureSignatureMismatch);
        Run("update-rejects-renamed-cross-version-artifact",
            "FindLocal rejects a validly signed 0.2.2 pair renamed to 0.2.1",
            UpdateRejectsRenamedCrossVersionArtifact);
        Run("update-ignores-subdirectory-artifacts",
            "FindLocal ignores artifacts placed in a subdirectory of the channel",
            UpdateIgnoresSubdirectoryArtifacts);

        Run("update-rejects-tampered-payload",
            "FindLocal rejects a payload with one flipped byte",
            UpdateRejectsTamperedPayload);
        Run("update-rejects-tampered-signature",
            "FindLocal rejects a signature with one flipped byte",
            UpdateRejectsTamperedSignature);
        Run("update-rejects-missing-signature",
            "FindLocal rejects a payload without a .sig file",
            UpdateRejectsMissingSignature);
        Run("update-rejects-oversized-signature",
            "FindLocal rejects a signature file larger than 1024 bytes",
            UpdateRejectsOversizedSignature);
        Run("update-rejects-oversized-payload",
            "FindLocal rejects a payload larger than 120 MiB before hashing it",
            UpdateRejectsOversizedPayload);
        Run("update-rejects-missing-public-key",
            "FindLocal rejects every artifact when release.pub is missing",
            UpdateRejectsMissingPublicKey);
        Run("update-skips-invalid-higher-and-accepts-lower-newer",
            "FindLocal skips a tampered higher version and finds the valid 0.2.1 artifact",
            UpdateSkipsInvalidHigherAndAcceptsLowerNewer);

        Run("update-rejects-cross-version-signature-substitution",
            "FindLocal rejects a valid signature created for another version name and payload",
            UpdateRejectsCrossVersionSignatureSubstitution);
        Run("update-rejects-payload-substitution-under-valid-signature",
            "FindLocal rejects a substituted payload kept under a valid 0.2.1 signature",
            UpdateRejectsPayloadSubstitutionUnderValidSignature);
        Run("update-rejects-artifact-signed-by-untrusted-key",
            "FindLocal rejects an artifact signed by a different disposable key",
            UpdateRejectsArtifactSignedByUntrustedKey);
        Run("update-rejects-cross-architecture-signed-artifact-renamed",
            "FindLocal rejects a validly signed arm64 artifact renamed to x64",
            UpdateRejectsCrossArchitectureSignedArtifactRenamed);

        Run("update-ignores-unfinished-staging-leftovers",
            "FindLocal ignores GUID-named signature and partial-payload staging leftovers",
            UpdateIgnoresUnfinishedStagingLeftovers);
        Run("update-rejects-truncated-final-artifact",
            "FindLocal rejects a truncated final-named payload carrying the full-payload signature",
            UpdateRejectsTruncatedFinalArtifact);
        Run("update-ignores-unfinished-signature-only-final",
            "FindLocal ignores a final-name .sig whose payload has not been moved into place",
            UpdateIgnoresUnfinishedSignatureOnlyFinal);
        Run("update-accepts-valid-next-to-staging-leftovers",
            "FindLocal still finds valid 0.2.1 next to unfinished higher-version staging files",
            UpdateAcceptsValidNextToStagingLeftovers);
        Run("update-returns-null-without-channel",
            "FindLocal returns null for a missing channel directory without creating it",
            UpdateReturnsNullWithoutChannel);

        Run("update-checkasync-offline-finds-valid",
            "CheckAsync finds a valid staged update offline when release-source.txt is absent",
            UpdateCheckAsyncOfflineFindsValid);
        Run("update-checkasync-offline-finds-dawnfold-0.3.0",
            "CheckAsync finds a valid staged Dawnfold-Setup-0.3.0-x64.exe offline",
            UpdateCheckAsyncOfflineFindsDawnfold030);
        Run("update-checkasync-without-key-returns-null",
            "CheckAsync returns null when release.pub is missing",
            UpdateCheckAsyncWithoutKeyReturnsNull);

        Run("install-rejects-tampered-artifact",
            "Install throws InvalidDataException for a tampered in-channel artifact",
            InstallRejectsTamperedArtifact);
        Run("install-rejects-substituted-signature",
            "Install throws InvalidDataException for a signature bound to another file name",
            InstallRejectsSubstitutedSignature);
        Run("install-rejects-outside-channel-input",
            "Install throws InvalidDataException for a file outside the channel",
            InstallRejectsOutsideChannelInput);
        Run("install-rejects-legacy-name-for-0.3.0",
            "Install rejects PatchCue-Setup-0.3.0-x64.exe even with a matching signature",
            InstallRejectsLegacyNameFor030);
        Run("install-rejects-dawnfold-name-with-legacy-signature",
            "Install rejects Dawnfold-Setup-0.3.0-x64.exe signed as PatchCue-Setup-0.3.0-x64.exe",
            InstallRejectsDawnfoldNameWithLegacySignature);
    }

    // ----- ReleasePolicy -------------------------------------------------

    private static void PolicyAcceptsCanonicalStableTags()
    {
        var cases = new[]
        {
            ("v0.2.1", "0.2.1"),
            ("v1.0.0", "1.0.0"),
            ("v10.20.30", "10.20.30"),
            ("v0.0.0", "0.0.0"),
            ("v2.0.1", "2.0.1"),
        };

        foreach (var (tag, expected) in cases)
        {
            var parsed = ReleasePolicy.Parse(tag);
            AssertTrue(parsed is not null, "ReleasePolicy.Parse(\"" + tag + "\") returned null");
            AssertEqual(expected, parsed!.ToString(), "ReleasePolicy.Parse(\"" + tag + "\")");
        }
    }

    private static void PolicyRejectsNonStableOrNonCanonicalTags()
    {
        var rejected = new string?[]
        {
            null,
            "",
            "v",
            "0.2.1",
            "V0.2.1",
            "v0.2",
            "v0.2.1.0",
            "v0.2.1.1",
            "v0.2.1-beta",
            "v0.2.1-rc.1",
            "v0.2.1+build.7",
            "v00.2.1",
            "v0.02.1",
            "v0.2.01",
            " v0.2.1",
            "v0.2.1 ",
            "v0.2.1\n",
            "v1.2.3-" + new string('a', 40),
            "latest",
            "v1..2",
            "v1.2.3.4.5",
            "v-1.2.3",
        };

        foreach (var tag in rejected)
        {
            var parsed = ReleasePolicy.Parse(tag);
            AssertTrue(parsed is null,
                "ReleasePolicy.Parse(\"" + Display(tag) + "\") should be rejected but returned " + parsed);
        }
    }

    private static void PolicyFileNameUsesPatchCueBefore030()
    {
        var cases = new[]
        {
            (new Version(0, 0, 0), "PatchCue-Setup-0.0.0-x64.exe"),
            (new Version(0, 2, 0), "PatchCue-Setup-0.2.0-x64.exe"),
            (new Version(0, 2, 1), "PatchCue-Setup-0.2.1-x64.exe"),
            (new Version(0, 2, 99), "PatchCue-Setup-0.2.99-x64.exe"),
            (new Version(0, 2, 100), "PatchCue-Setup-0.2.100-x64.exe"),
        };
        foreach (var (version, expected) in cases)
        {
            AssertEqual(expected, ReleasePolicy.FileName(version), "legacy filename for " + version);
            AssertEqual(version.ToString(), ReleasePolicy.ParseFileName(expected)?.ToString(),
                "legacy roundtrip for " + expected);
        }
    }

    private static void PolicyFileNameUsesDawnfoldFrom030()
    {
        var cases = new[]
        {
            (new Version(0, 3, 0), "Dawnfold-Setup-0.3.0-x64.exe"),
            (new Version(0, 3, 1), "Dawnfold-Setup-0.3.1-x64.exe"),
            (new Version(0, 3, 99), "Dawnfold-Setup-0.3.99-x64.exe"),
            (new Version(0, 10, 0), "Dawnfold-Setup-0.10.0-x64.exe"),
            (new Version(1, 0, 0), "Dawnfold-Setup-1.0.0-x64.exe"),
            (new Version(12, 34, 56), "Dawnfold-Setup-12.34.56-x64.exe"),
        };
        foreach (var (version, expected) in cases)
        {
            AssertEqual(expected, ReleasePolicy.FileName(version), "Dawnfold filename for " + version);
            AssertEqual(version.ToString(), ReleasePolicy.ParseFileName(expected)?.ToString(),
                "Dawnfold roundtrip for " + expected);
        }
    }

    private static void PolicyFileNameRejectsWrongBrandNames()
    {
        var rejected = new[]
        {
            "Dawnfold-Setup-0.0.0-x64.exe",
            "Dawnfold-Setup-0.2.0-x64.exe",
            "Dawnfold-Setup-0.2.1-x64.exe",
            "Dawnfold-Setup-0.2.99-x64.exe",
            "PatchCue-Setup-0.3.0-x64.exe",
            "PatchCue-Setup-0.3.1-x64.exe",
            "PatchCue-Setup-0.10.0-x64.exe",
            "PatchCue-Setup-1.0.0-x64.exe",
            "dawnfold-Setup-0.3.0-x64.exe",
            "Dawnfold-Setup-0.3.0-x64.EXE",
            "Dawnfold-Setup-0.3.00-x64.exe",
            "Dawnfold-Setup-00.3.0-x64.exe",
            "Dawnfold-Setup-0.03.0-x64.exe",
            "Dawnfold-Setup-0.3-x64.exe",
            "Dawnfold-Setup-0.3.0.0-x64.exe",
            "Dawnfold-Setup-0.3.0-beta-x64.exe",
            "Dawnfold-Setup-0.3.0-arm64.exe",
            "Dawnfold-Setup-0.3.0-x64.exe.bak",
            "Dawnfold-Setup-0.3.0-x64.exe ",
            "Dawnfold-Setup--x64.exe",
            "Other-Dawnfold-Setup-0.3.0-x64.exe",
        };
        foreach (var name in rejected)
        {
            var parsed = ReleasePolicy.ParseFileName(name);
            AssertTrue(parsed is null,
                "ParseFileName(\"" + name + "\") should be rejected but returned " + parsed);
        }
    }

    // ----- Version acceptance -------------------------------------------

    private static void UpdateAcceptsSignedNewerStable()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("accept-newer");
        var path = StageSigned(_trustedKey, channel, SetupName, Payload("0.2.1"));
        using var updates = new Updates(channel);
        ExpectFound(updates, path, "signed 0.2.1 is newer than simulated 0.2.0");
    }

    private static void UpdateAcceptsSignedDawnfold030()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("accept-dawnfold-030");
        var path = StageSigned(_trustedKey, channel, Dawnfold030Name, Payload("0.3.0"));
        using var updates = new Updates(channel);
        ExpectFound(updates, path, "signed Dawnfold-Setup-0.3.0-x64.exe is newer than simulated 0.2.0");
    }

    private static void UpdateDiscoversLegacyAndDawnfoldNamesAndSelectsHigher()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("both-basename-families");
        StageSigned(_trustedKey, channel, "PatchCue-Setup-0.2.99-x64.exe", Payload("0.2.99"));
        var dawnfold = StageSigned(_trustedKey, channel, Dawnfold030Name, Payload("0.3.0"));
        using var updates = new Updates(channel);
        ExpectFound(updates, dawnfold, "Dawnfold 0.3.0 must win over legacy PatchCue 0.2.99");
    }

    private static void UpdateRejectsWrongBrandNamesEvenWhenSigned()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("wrong-brand-names");
        var names = new[]
        {
            "Dawnfold-Setup-0.2.1-x64.exe",
            "Dawnfold-Setup-0.2.99-x64.exe",
            "PatchCue-Setup-0.3.0-x64.exe",
            "PatchCue-Setup-0.3.1-x64.exe",
            "PatchCue-Setup-0.10.0-x64.exe",
        };
        foreach (var name in names)
        {
            StageSigned(_trustedKey, channel, name, Payload(name));
        }
        using var updates = new Updates(channel);
        ExpectRejected(updates, "wrong-brand names must be ignored even when validly signed");
    }

    private static void UpdateSkipsWrongBrand030AndFindsLegacy()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("skip-wrong-brand-030");
        var legacy = StageSigned(_trustedKey, channel, SetupName, Payload("0.2.1"));
        StageSigned(_trustedKey, channel, "PatchCue-Setup-0.3.0-x64.exe", Payload("wrong-brand-0.3.0"));
        using var updates = new Updates(channel);
        ExpectFound(updates, legacy, "valid legacy 0.2.1 must still be found next to wrong-brand 0.3.0");
    }

    private static void UpdateRejectsDawnfoldSignatureBoundToLegacyName()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("dawnfold-legacy-signature");
        var payload = Payload("dawnfold-signed-as-legacy");
        WriteFile(channel, Dawnfold030Name, payload);
        WriteFile(channel, Dawnfold030Name + ".sig",
            SignPayload(_trustedKey, "PatchCue-Setup-0.3.0-x64.exe", payload));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "Dawnfold-Setup-0.3.0-x64.exe must not accept a PatchCue-Setup-0.3.0-x64.exe signature");
    }

    private static void UpdateRejectsDawnfold030MissingSignature()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("dawnfold-missing-signature");
        WriteFile(channel, Dawnfold030Name, Payload("dawnfold-missing-signature"));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "Dawnfold-Setup-0.3.0-x64.exe without .sig must be rejected");
    }

    private static void UpdateRejectsTamperedDawnfold030Payload()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("dawnfold-tampered-payload");
        var path = StageSigned(_trustedKey, channel, Dawnfold030Name, Payload("dawnfold-tamper"));
        var bytes = File.ReadAllBytes(path);
        bytes[bytes.Length / 2] ^= 0x02;
        File.WriteAllBytes(path, bytes);
        using var updates = new Updates(channel);
        ExpectRejected(updates, "one flipped byte in Dawnfold-Setup-0.3.0-x64.exe must be rejected");
    }

    private static void UpdateSkipsInvalidHigherDawnfoldAndAccepts030()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("skip-invalid-higher-dawnfold");
        var lower = StageSigned(_trustedKey, channel, Dawnfold030Name, Payload("0.3.0"));
        var higher = StageSigned(_trustedKey, channel, "Dawnfold-Setup-0.4.0-x64.exe", Payload("0.4.0"));
        var bytes = File.ReadAllBytes(higher);
        bytes[0] ^= 0x20;
        File.WriteAllBytes(higher, bytes);
        using var updates = new Updates(channel);
        ExpectFound(updates, lower, "tampered Dawnfold 0.4.0 must be skipped in favor of valid 0.3.0");
    }

    private static void UpdateRejectsCurrentVersion()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("current");
        StageSigned(_trustedKey, channel, "PatchCue-Setup-0.2.0-x64.exe", Payload("0.2.0"));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "signed 0.2.0 equals simulated current 0.2.0");
    }

    private static void UpdateRejectsLowerVersions()
    {
        InstallPublicKey(_trustedKey);
        foreach (var version in new[] { "0.1.9", "0.1.99", "0.0.1", "0.0.0" })
        {
            var channel = NewChannel("lower-" + version);
            StageSigned(_trustedKey, channel, "PatchCue-Setup-" + version + "-x64.exe", Payload(version));
            using var updates = new Updates(channel);
            ExpectRejected(updates, "signed " + version + " is lower than simulated 0.2.0");
        }
    }

    private static void UpdateComparesVersionPartsNumerically()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("numeric-order");
        StageSigned(_trustedKey, channel, "PatchCue-Setup-0.2.9-x64.exe", Payload("0.2.9"));
        StageSigned(_trustedKey, channel, "PatchCue-Setup-0.2.10-x64.exe", Payload("0.2.10"));
        var highest = StageSigned(_trustedKey, channel, "Dawnfold-Setup-0.10.0-x64.exe", Payload("0.10.0"));
        using var updates = new Updates(channel);
        ExpectFound(updates, highest, "highest numeric version 0.10.0 must win");
    }

    private static void UpdateIgnoresPrereleaseAndFourPartNames()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("nonstable-names");
        var names = new[]
        {
            "PatchCue-Setup-0.2.1-beta-x64.exe",
            "PatchCue-Setup-0.2.1-rc.1-x64.exe",
            "PatchCue-Setup-0.2.1+build.7-x64.exe",
            "PatchCue-Setup-0.2.1.0-x64.exe",
            "PatchCue-Setup-0.2.1.2-x64.exe",
            "Dawnfold-Setup-0.3.0-beta-x64.exe",
            "Dawnfold-Setup-0.3.0.0-x64.exe",
        };
        foreach (var name in names)
        {
            StageSigned(_trustedKey, channel, name, Payload(name));
        }

        using var updates = new Updates(channel);
        ExpectRejected(updates, "prerelease/four-part file names must not be accepted");
    }

    private static void UpdateIgnoresNoncanonicalFileNames()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("noncanonical-names");
        var names = new[]
        {
            "PatchCue-Setup-00.2.1-x64.exe",
            "PatchCue-Setup-0.02.1-x64.exe",
            "PatchCue-Setup-0.2.01-x64.exe",
            "PatchCue-Setup-0.2.1--x64.exe",
            "PatchCue-Setup-0.2.1 -x64.exe",
            "PatchCue-Setup-0.2.1-x64.EXE",
            "Dawnfold-Setup-00.3.0-x64.exe",
            "Dawnfold-Setup-0.03.0-x64.exe",
            "Dawnfold-Setup-0.3.00-x64.exe",
            "Dawnfold-Setup-0.3.0-x64.EXE",
            "dawnfold-Setup-0.3.0-x64.exe",
        };
        foreach (var name in names)
        {
            StageSigned(_trustedKey, channel, name, Payload(name));
        }

        using var updates = new Updates(channel);
        ExpectRejected(updates, "noncanonical names must not be accepted even when signed");
    }

    private static void UpdateRejectsNonX64Architecture()
    {
        InstallPublicKey(_trustedKey);
        var names = new[]
        {
            "PatchCue-Setup-0.2.1-arm64.exe",
            "PatchCue-Setup-0.2.1-x86.exe",
            "PatchCue-Setup-0.2.1-amd64.exe",
            "PatchCue-Setup-0.2.1-win-arm64.exe",
            "Dawnfold-Setup-0.3.0-arm64.exe",
            "Dawnfold-Setup-0.3.0-x86.exe",
        };
        foreach (var name in names)
        {
            var channel = NewChannel("architecture");
            StageSigned(_trustedKey, channel, name, Payload(name));
            using var updates = new Updates(channel);
            ExpectRejected(updates, "non-x64 artifact " + name + " must be ignored");
        }
    }

    private static void UpdateRejectsArchitectureSignatureMismatch()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("architecture-sig");
        var payload = Payload("x64-with-arm64-signature");
        WriteFile(channel, SetupName, payload);
        WriteFile(channel, SetupName + ".sig",
            SignPayload(_trustedKey, "PatchCue-Setup-0.2.1-arm64.exe", payload));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "x64 filename with signature bound to arm64 name");
    }

    private static void UpdateRejectsRenamedCrossVersionArtifact()
    {
        InstallPublicKey(_trustedKey);
        var sourceChannel = NewChannel("renamed-source");
        var source = StageSigned(_trustedKey, sourceChannel, "PatchCue-Setup-0.2.2-x64.exe", Payload("0.2.2"));
        var channel = NewChannel("renamed-target");
        File.Copy(source, Path.Combine(channel, SetupName));
        File.Copy(source + ".sig", Path.Combine(channel, SetupName + ".sig"));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "valid 0.2.2 pair renamed to 0.2.1");
    }

    private static void UpdateIgnoresSubdirectoryArtifacts()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("subdirectory");
        var nested = Path.Combine(channel, "nested");
        Directory.CreateDirectory(nested);
        StageSigned(_trustedKey, nested, SetupName, Payload("nested"));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "artifact in a subdirectory must be ignored");
    }

    // ----- Tampering ----------------------------------------------------

    private static void UpdateRejectsTamperedPayload()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("tampered-payload");
        var path = StageSigned(_trustedKey, channel, SetupName, Payload("tamper-payload"));
        var bytes = File.ReadAllBytes(path);
        bytes[bytes.Length / 2] ^= 0x01;
        File.WriteAllBytes(path, bytes);
        using var updates = new Updates(channel);
        ExpectRejected(updates, "one flipped payload byte must invalidate the signature");
    }

    private static void UpdateRejectsTamperedSignature()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("tampered-signature");
        var path = StageSigned(_trustedKey, channel, SetupName, Payload("tamper-signature"));
        var signaturePath = path + ".sig";
        var signature = File.ReadAllBytes(signaturePath);
        signature[0] ^= 0x80;
        File.WriteAllBytes(signaturePath, signature);
        using var updates = new Updates(channel);
        ExpectRejected(updates, "one flipped signature byte must be rejected");
    }

    private static void UpdateRejectsMissingSignature()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("missing-signature");
        WriteFile(channel, SetupName, Payload("missing-signature"));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "payload without .sig must be rejected");
    }

    private static void UpdateRejectsOversizedSignature()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("oversized-signature");
        var payload = Payload("oversized-signature");
        WriteFile(channel, SetupName, payload);
        var signature = SignPayload(_trustedKey, SetupName, payload);
        var oversized = new byte[1025];
        Array.Copy(signature, oversized, Math.Min(signature.Length, oversized.Length));
        WriteFile(channel, SetupName + ".sig", oversized);
        using var updates = new Updates(channel);
        ExpectRejected(updates, "signature larger than 1024 bytes must be rejected before verification");
    }

    private static void UpdateRejectsOversizedPayload()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("oversized-payload");
        var payload = Payload("oversized-payload");
        var signature = SignPayload(_trustedKey, SetupName, payload);
        var path = WriteFile(channel, SetupName, payload);
        using (var stream = new FileStream(path, FileMode.Open, FileAccess.Write, FileShare.None))
        {
            stream.SetLength(MaxArtifactBytes + 1L);
        }

        WriteFile(channel, SetupName + ".sig", signature);
        using var updates = new Updates(channel);
        ExpectRejected(updates, "payload larger than 120 MiB must be rejected before hashing");
    }

    private static void UpdateRejectsMissingPublicKey()
    {
        var channel = NewChannel("missing-pubkey");
        StageSigned(_trustedKey, channel, SetupName, Payload("missing-pubkey"));
        RemovePublicKey();
        AssertTrue(!File.Exists(PublicKeyPath), "release.pub should be absent for this check");
        using var updates = new Updates(channel);
        ExpectRejected(updates, "no release.pub means no update is accepted");
    }

    private static void UpdateSkipsInvalidHigherAndAcceptsLowerNewer()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("skip-invalid-higher");
        var lower = StageSigned(_trustedKey, channel, SetupName, Payload("0.2.1"));
        var higher = StageSigned(_trustedKey, channel, "PatchCue-Setup-0.2.2-x64.exe", Payload("0.2.2"));
        var bytes = File.ReadAllBytes(higher);
        bytes[0] ^= 0x40;
        File.WriteAllBytes(higher, bytes);
        using var updates = new Updates(channel);
        ExpectFound(updates, lower, "tampered 0.2.2 must be skipped in favor of valid 0.2.1");
    }

    // ----- Substituted signed payloads ----------------------------------

    private static void UpdateRejectsCrossVersionSignatureSubstitution()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("cross-version-signature");
        WriteFile(channel, SetupName, Payload("0.2.1-payload"));
        WriteFile(channel, SetupName + ".sig",
            SignPayload(_trustedKey, "PatchCue-Setup-0.2.2-x64.exe", Payload("0.2.2-payload")));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "valid signature for another version must not authorize 0.2.1");
    }

    private static void UpdateRejectsPayloadSubstitutionUnderValidSignature()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("payload-substitution");
        var path = StageSigned(_trustedKey, channel, SetupName, Payload("original-0.2.1"));
        File.WriteAllBytes(path, Payload("substituted-0.2.1-with-different-content"));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "substituted payload must not match the retained 0.2.1 signature");
    }

    private static void UpdateRejectsArtifactSignedByUntrustedKey()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("untrusted-key");
        StageSigned(_otherKey, channel, SetupName, Payload("other-key"));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "artifact signed by a different disposable key must be rejected");
    }

    private static void UpdateRejectsCrossArchitectureSignedArtifactRenamed()
    {
        InstallPublicKey(_trustedKey);
        var sourceChannel = NewChannel("arm64-source");
        var source = StageSigned(_trustedKey, sourceChannel, "PatchCue-Setup-0.2.1-arm64.exe", Payload("arm64"));
        var channel = NewChannel("arm64-renamed");
        File.Copy(source, Path.Combine(channel, SetupName));
        File.Copy(source + ".sig", Path.Combine(channel, SetupName + ".sig"));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "valid arm64 artifact renamed to x64 must be rejected");
    }

    // ----- Unfinished download states -----------------------------------

    private static void UpdateIgnoresUnfinishedStagingLeftovers()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("staging-leftovers");
        var full = Payload("full-0.2.1");
        var signature = SignPayload(_trustedKey, SetupName, full);
        var stagedId = Guid.NewGuid().ToString("N");
        WriteFile(channel, stagedId + ".sig", signature);
        WriteFile(channel, stagedId, full.AsSpan(0, 10).ToArray());
        var signatureOnlyId = Guid.NewGuid().ToString("N");
        WriteFile(channel, signatureOnlyId + ".sig", signature);
        using var updates = new Updates(channel);
        ExpectRejected(updates, "GUID-named staging leftovers must be ignored");
    }

    private static void UpdateRejectsTruncatedFinalArtifact()
    {
        InstallPublicKey(_trustedKey);
        var full = Payload("truncated-full");
        var signature = SignPayload(_trustedKey, SetupName, full);
        foreach (var length in new[] { 0, 1, full.Length - 1 })
        {
            var channel = NewChannel("truncated-" + length);
            WriteFile(channel, SetupName, full.AsSpan(0, length).ToArray());
            WriteFile(channel, SetupName + ".sig", signature);
            using var updates = new Updates(channel);
            ExpectRejected(updates, "truncated payload (" + length + " of " + full.Length + " bytes) must be rejected");
        }
    }

    private static void UpdateIgnoresUnfinishedSignatureOnlyFinal()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("sig-only-final");
        var full = Payload("sig-before-payload");
        WriteFile(channel, SetupName + ".sig", SignPayload(_trustedKey, SetupName, full));
        using var updates = new Updates(channel);
        ExpectRejected(updates, "final-name signature without payload must be ignored");
    }

    private static void UpdateAcceptsValidNextToStagingLeftovers()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("valid-with-staging");
        var valid = StageSigned(_trustedKey, channel, SetupName, Payload("valid-0.2.1"));
        var stagedId = Guid.NewGuid().ToString("N");
        var higherPayload = Payload("staged-0.2.2");
        WriteFile(channel, stagedId + ".sig",
            SignPayload(_trustedKey, "PatchCue-Setup-0.2.2-x64.exe", higherPayload));
        WriteFile(channel, stagedId, higherPayload.AsSpan(0, 12).ToArray());
        WriteFile(channel, "PatchCue-Setup-0.2.2-x64.exe.sig",
            SignPayload(_trustedKey, "PatchCue-Setup-0.2.2-x64.exe", higherPayload));
        using var updates = new Updates(channel);
        ExpectFound(updates, valid, "valid 0.2.1 must be found despite unfinished higher-version staging files");
    }

    private static void UpdateReturnsNullWithoutChannel()
    {
        InstallPublicKey(_trustedKey);
        var missing = Path.Combine(_workRoot, "missing-channel-" + Guid.NewGuid().ToString("N"));
        using var updates = new Updates(missing);
        ExpectRejected(updates, "missing channel directory must yield no update");
        AssertTrue(!Directory.Exists(missing), "FindLocal must not create the channel directory");
    }

    // ----- CheckAsync and Install boundaries ----------------------------

    private static void UpdateCheckAsyncOfflineFindsValid()
    {
        InstallPublicKey(_trustedKey);
        AssertTrue(!File.Exists(RepositoryPath),
            "release-source.txt must be absent so CheckAsync cannot perform a download");
        var channel = NewChannel("check-async");
        var path = StageSigned(_trustedKey, channel, SetupName, Payload("check-async"));
        using var updates = new Updates(channel);
        var found = updates.CheckAsync(CancellationToken.None).GetAwaiter().GetResult();
        if (found is null)
        {
            throw new CheckFailedException("CheckAsync returned null for a valid staged offline update");
        }

        if (!string.Equals(Path.GetFullPath(found), Path.GetFullPath(path), StringComparison.OrdinalIgnoreCase))
        {
            throw new CheckFailedException("CheckAsync returned " + Path.GetFileName(found) +
                " instead of " + Path.GetFileName(path));
        }

        AssertTrue(!File.Exists(RepositoryPath), "release-source.txt must remain absent");
    }

    private static void UpdateCheckAsyncOfflineFindsDawnfold030()
    {
        InstallPublicKey(_trustedKey);
        AssertTrue(!File.Exists(RepositoryPath),
            "release-source.txt must be absent so CheckAsync cannot perform a download");
        var channel = NewChannel("check-async-dawnfold-030");
        var path = StageSigned(_trustedKey, channel, Dawnfold030Name, Payload("check-async-dawnfold-030"));
        using var updates = new Updates(channel);
        var found = updates.CheckAsync(CancellationToken.None).GetAwaiter().GetResult();
        if (found is null)
        {
            throw new CheckFailedException("CheckAsync returned null for a valid staged Dawnfold 0.3.0 update");
        }

        if (!string.Equals(Path.GetFullPath(found), Path.GetFullPath(path), StringComparison.OrdinalIgnoreCase))
        {
            throw new CheckFailedException("CheckAsync returned " + Path.GetFileName(found) +
                " instead of " + Path.GetFileName(path));
        }
    }

    private static void UpdateCheckAsyncWithoutKeyReturnsNull()
    {
        var channel = NewChannel("check-async-no-key");
        RemovePublicKey();
        using var updates = new Updates(channel);
        var found = updates.CheckAsync(CancellationToken.None).GetAwaiter().GetResult();
        AssertTrue(found is null, "CheckAsync must return null when release.pub is missing");
    }

    private static void InstallRejectsTamperedArtifact()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("install-tampered");
        var path = StageSigned(_trustedKey, channel, SetupName, Payload("install-tampered"));
        var bytes = File.ReadAllBytes(path);
        bytes[bytes.Length - 1] ^= 0x01;
        File.WriteAllBytes(path, bytes);
        using var updates = new Updates(channel);
        ExpectInvalidData(() => updates.Install(path),
            "Install must reject a tampered in-channel artifact before Process.Start");
    }

    private static void InstallRejectsSubstitutedSignature()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("install-substituted");
        var payload = Payload("install-substituted");
        WriteFile(channel, SetupName, payload);
        WriteFile(channel, SetupName + ".sig",
            SignPayload(_trustedKey, "PatchCue-Setup-0.2.2-x64.exe", payload));
        using var updates = new Updates(channel);
        ExpectInvalidData(() => updates.Install(Path.Combine(channel, SetupName)),
            "Install must reject a signature bound to another filename before Process.Start");
    }

    private static void InstallRejectsOutsideChannelInput()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("install-inside");
        var outside = NewChannel("install-outside");
        var payload = Payload("outside");
        var path = WriteFile(outside, SetupName, payload);
        // The signature is intentionally invalid as well, so even a hypothetical
        // path-check regression could not reach Process.Start.
        WriteFile(outside, SetupName + ".sig",
            SignPayload(_trustedKey, "PatchCue-Setup-0.2.2-x64.exe", payload));
        using var updates = new Updates(channel);
        ExpectInvalidData(() => updates.Install(path),
            "Install must reject an outside-channel file");
    }

    private static void InstallRejectsLegacyNameFor030()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("install-legacy-name-030");
        var legacyName = "PatchCue-Setup-0.3.0-x64.exe";
        var payload = Payload("install-legacy-030");
        var path = WriteFile(channel, legacyName, payload);
        WriteFile(channel, legacyName + ".sig", SignPayload(_trustedKey, legacyName, payload));
        using var updates = new Updates(channel);
        ExpectInvalidData(() => updates.Install(path),
            "Install must reject PatchCue-Setup-0.3.0-x64.exe even with a matching signature");
    }

    private static void InstallRejectsDawnfoldNameWithLegacySignature()
    {
        InstallPublicKey(_trustedKey);
        var channel = NewChannel("install-dawnfold-legacy-signature");
        var payload = Payload("install-dawnfold-legacy-signature");
        var path = WriteFile(channel, Dawnfold030Name, payload);
        WriteFile(channel, Dawnfold030Name + ".sig",
            SignPayload(_trustedKey, "PatchCue-Setup-0.3.0-x64.exe", payload));
        using var updates = new Updates(channel);
        ExpectInvalidData(() => updates.Install(path),
            "Install must reject a Dawnfold-Setup-0.3.0 signature bound to the legacy basename");
    }

    // ----- Framework helpers --------------------------------------------

    private static void Run(string id, string description, Action test)
    {
        _total++;
        try
        {
            test();
            _passed++;
            Console.WriteLine("PASS " + id + " - " + description);
        }
        catch (CheckFailedException error)
        {
            _failed++;
            FailedChecks.Add(id);
            Console.WriteLine("FAIL " + id + " - " + description + ": " + error.Message);
        }
        catch (Exception error)
        {
            _failed++;
            FailedChecks.Add(id);
            Console.WriteLine("FAIL " + id + " - " + description + ": unexpected " +
                error.GetType().Name + ": " + error.Message);
        }
    }

    private static void AssertTrue(bool condition, string message)
    {
        if (!condition) throw new CheckFailedException(message);
    }

    private static void AssertEqual(string expected, string? actual, string context)
    {
        if (!string.Equals(expected, actual, StringComparison.Ordinal))
        {
            throw new CheckFailedException(context + ": expected \"" + expected + "\", got \"" +
                (actual ?? "<null>") + "\"");
        }
    }

    private static void ExpectFound(Updates updates, string expectedPath, string context)
    {
        var found = updates.FindLocal();
        if (found is null)
        {
            throw new CheckFailedException(context + ": expected " + Path.GetFileName(expectedPath) +
                " but FindLocal returned null");
        }

        if (!string.Equals(Path.GetFullPath(found), Path.GetFullPath(expectedPath), StringComparison.OrdinalIgnoreCase))
        {
            throw new CheckFailedException(context + ": expected " + Path.GetFileName(expectedPath) +
                " but got " + Path.GetFileName(found));
        }
    }

    private static void ExpectRejected(Updates updates, string context)
    {
        string? found;
        try
        {
            found = updates.FindLocal();
        }
        catch (Exception error)
        {
            throw new CheckFailedException(context + ": FindLocal threw " +
                error.GetType().Name + ": " + error.Message);
        }

        if (found is not null)
        {
            throw new CheckFailedException(context + ": FindLocal accepted " + Path.GetFileName(found));
        }
    }

    private static void ExpectInvalidData(Action action, string context)
    {
        try
        {
            action();
        }
        catch (InvalidDataException)
        {
            return;
        }
        catch (Exception error)
        {
            throw new CheckFailedException(context + ": expected InvalidDataException, got " +
                error.GetType().Name + ": " + error.Message);
        }

        throw new CheckFailedException(context + ": call returned successfully (would have attempted to start the installer)");
    }

    private static string NewChannel(string label)
    {
        _channelSequence++;
        var directory = Path.Combine(_workRoot, "channel-" + _channelSequence.ToString("D2") + "-" + label);
        Directory.CreateDirectory(directory);
        return directory;
    }

    private static void InstallPublicKey(RSA key)
    {
        File.WriteAllBytes(PublicKeyPath, key.ExportSubjectPublicKeyInfo());
    }

    private static void RemovePublicKey()
    {
        if (File.Exists(PublicKeyPath)) File.Delete(PublicKeyPath);
    }

    private static byte[] Payload(string label)
    {
        // Synthetic text fixture only; deliberately not a PE executable.
        return Encoding.UTF8.GetBytes(
            "PATCHCUE SYNTHETIC TEST PAYLOAD - NOT AN EXECUTABLE INSTALLER\n" + label + "\n");
    }

    private static byte[] SignPayload(RSA key, string signedFileName, byte[] payload)
    {
        // Mirrors desktop/build.ps1: UTF-8(file name + LF + uppercase SHA-256 hex), RSA PKCS#1 SHA-256.
        var digest = Convert.ToHexString(SHA256.HashData(payload));
        var message = Encoding.UTF8.GetBytes(signedFileName + "\n" + digest);
        return key.SignData(message, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
    }

    private static string WriteFile(string channel, string fileName, byte[] content)
    {
        var path = Path.Combine(channel, fileName);
        File.WriteAllBytes(path, content);
        return path;
    }

    private static string StageSigned(RSA key, string channel, string fileName, byte[] payload)
    {
        var path = WriteFile(channel, fileName, payload);
        WriteFile(channel, fileName + ".sig", SignPayload(key, fileName, payload));
        return path;
    }

    private static string Display(string? value)
    {
        return value is null ? "<null>" : value.Replace("\r", "\\r").Replace("\n", "\\n");
    }

    private sealed class CheckFailedException : Exception
    {
        public CheckFailedException(string message) : base(message)
        {
        }
    }
}
