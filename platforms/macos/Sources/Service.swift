import Foundation

enum ReaderError: LocalizedError {
    case message(String)
    var errorDescription: String? {
        switch self {
        case let .message(text): return text
        }
    }
}

@MainActor
final class Service {
    let origin = "http://127.0.0.1:8765"
    private var child: Process?
    private let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 30
        config.urlCache = nil
        return URLSession(configuration: config)
    }()

    private func health() async throws -> [String: String] {
        let url = URL(string: origin + "/api/health")!
        let (data, response) = try await session.data(from: url)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else {
            throw ReaderError.message("Port 8765 is in use by another service.")
        }
        return try JSONDecoder().decode([String: String].self, from: data)
    }

    func connect() async throws {
        let identity: [String: String]
        do {
            identity = try await health()
        } catch let error as URLError where error.code == .cannotConnectToHost {
            try start()
            for _ in 0..<40 {
                try await Task.sleep(for: .milliseconds(150))
                if let info: [String: String] = try? await health(),
                   info["service"] == "patchcue-news" { return }
                if child?.isRunning != true { break }
            }
            throw ReaderError.message("Could not start Dawnfold. Check that Python 3.11 or later is installed.")
        }
        guard identity["service"] == "patchcue-news" else {
            throw ReaderError.message("Port 8765 is in use by another service.")
        }
    }

    private func start() throws {
        guard child?.isRunning != true else { return }
        let files = FileManager.default
        let runtime = Bundle.main.resourceURL?.appendingPathComponent("python/bin/python3").path
        let candidates = [runtime, ProcessInfo.processInfo.environment["DAWNFOLD_PYTHON"],
                          "/opt/homebrew/bin/python3", "/usr/local/bin/python3",
                          "/usr/bin/python3"].compactMap { $0 }
        guard let python = candidates.first(where: { files.isExecutableFile(atPath: $0) }) else {
            throw ReaderError.message("Install Python 3.11 or later, then reconnect.")
        }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        process.currentDirectoryURL = Bundle.main.resourceURL
        process.arguments = ["-B", "-E", "-s", "-m", "patchcue", "sidebar"]
        var env = ProcessInfo.processInfo.environment
        if env["SSL_CERT_FILE"] == nil { env["SSL_CERT_FILE"] = "/etc/ssl/cert.pem" }
        let home = files.homeDirectoryForCurrentUser.path
        let paths = [home + "/.local/bin", home + "/.opencode/bin", "/opt/homebrew/bin",
                     "/usr/local/bin", env["PATH"] ?? "/usr/bin:/bin"]
        env["PATH"] = paths.joined(separator: ":")
        process.environment = env
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        child = process
    }

    func stop() {
        if child?.isRunning == true { child?.terminate() }
    }
}
