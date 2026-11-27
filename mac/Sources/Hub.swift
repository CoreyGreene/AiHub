// The hub server: started by the app (python3 start.py in the AiHub folder), or found already running (started
// in Terminal, say). Either way, quitting the app stops it, and the tools it started.

import Darwin
import Foundation

final class Hub {
    enum State: Equatable {
        case starting, running, stopping, stopped
        case failed(String)
    }

    let folder: URL
    let port: Int
    private(set) var state: State = .stopped { didSet { if state != oldValue { onChange?() } } }
    private(set) var startedHere = false  // false: it was already running when the app opened
    var onChange: (() -> Void)?
    private var pid: pid_t = 0
    private var exitWatch: DispatchSourceProcess?

    init(folder: URL, port: Int) {
        self.folder = folder
        self.port = port
    }

    var url: URL { URL(string: "http://localhost:\(port)/")! }
    var logFile: URL { folder.appendingPathComponent("logs/hub.log") }

    /// Is a hub answering on the port? (Its status page, so it's the hub and not something else.)
    func answering() async -> Bool {
        var request = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/hub/api/status")!)
        request.timeoutInterval = 1
        guard let (_, response) = try? await URLSession.shared.data(for: request) else { return false }
        return (response as? HTTPURLResponse)?.statusCode == 200
    }

    /// Use the running hub, or start one; then wait until it answers.
    @MainActor
    func begin() async {
        if await answering() {
            startedHere = false
            state = .running
            return
        }
        state = .starting
        do {
            try spawn()
        } catch {
            state = .failed(error.localizedDescription)
            return
        }
        startedHere = true
        for _ in 0..<600 {  // up to 5 minutes: the first run installs the hub's Python packages
            if await answering() {
                state = .running
                return
            }
            if pid == 0 {
                state = .failed("AI Hub stopped while starting. Its log is \(logFile.path).")
                return
            }
            try? await Task.sleep(nanoseconds: 500_000_000)
        }
        state = .failed("AI Hub didn't start in 5 minutes. Its log is \(logFile.path).")
    }

    /// Stop the hub (whoever started it): Ctrl+C's signal, so it stops its tools first; harder if it doesn't end.
    func end(completion: @escaping () -> Void) {
        guard let target = startedHere && pid != 0 ? pid : listener() else {
            completion()
            return
        }
        state = .stopping
        DispatchQueue.global().async {
            kill(target, SIGINT)
            for (seconds, signal) in [(60.0, SIGTERM), (10.0, SIGKILL)] {
                let deadline = Date().addingTimeInterval(seconds)
                while Date() < deadline, kill(target, 0) == 0 { usleep(200_000) }
                if kill(target, 0) != 0 { break }
                kill(target, signal)
            }
            DispatchQueue.main.async {
                self.state = .stopped
                completion()
            }
        }
    }

    /// The process answering on the hub's port (a hub started some other way), or nil.
    private func listener() -> pid_t? {
        let lsof = Process()
        lsof.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        lsof.arguments = ["-nP", "-t", "-iTCP:\(port)", "-sTCP:LISTEN"]
        let out = Pipe()
        lsof.standardOutput = out
        lsof.standardError = FileHandle.nullDevice
        guard (try? lsof.run()) != nil else { return nil }
        lsof.waitUntilExit()
        let text = String(decoding: out.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        return text.split(separator: "\n").compactMap { pid_t($0) }.first
    }

    // ---- starting it ----

    private struct SpawnError: LocalizedError {
        let errorDescription: String?
    }

    private func python() -> String? {
        let own = folder.appendingPathComponent(".venv/bin/python").path
        if FileManager.default.isExecutableFile(atPath: own) { return own }
        // the first run makes .venv: it needs Python 3.10 or newer (macOS's own /usr/bin/python3 is older)
        return ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"]
            .first { FileManager.default.isExecutableFile(atPath: $0) }
    }

    private func spawn() throws {
        guard FileManager.default.fileExists(atPath: folder.appendingPathComponent("start.py").path) else {
            throw SpawnError(errorDescription: "There's no start.py in \(folder.path).")
        }
        guard let python = python() else {
            throw SpawnError(errorDescription: "Python 3 isn't installed (brew install python).")
        }
        try FileManager.default.createDirectory(at: logFile.deletingLastPathComponent(), withIntermediateDirectories: true)
        let log = open(logFile.path, O_WRONLY | O_CREAT | O_APPEND, 0o644)
        guard log >= 0 else { throw SpawnError(errorDescription: "Can't write \(logFile.path).") }
        defer { close(log) }
        let stamp = "\n==== \(Date()) started by the AI Hub app\n"
        _ = stamp.withCString { write(log, $0, strlen($0)) }

        var actions: posix_spawn_file_actions_t?
        posix_spawn_file_actions_init(&actions)
        defer { posix_spawn_file_actions_destroy(&actions) }
        posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0)
        posix_spawn_file_actions_adddup2(&actions, log, 1)
        posix_spawn_file_actions_adddup2(&actions, log, 2)
        posix_spawn_file_actions_addchdir_np(&actions, folder.path)
        var attributes: posix_spawnattr_t?
        posix_spawnattr_init(&attributes)
        defer { posix_spawnattr_destroy(&attributes) }
        posix_spawnattr_setflags(&attributes, Int16(POSIX_SPAWN_SETPGROUP))  // its own group, like a terminal's
        posix_spawnattr_setpgroup(&attributes, 0)

        // An app's surroundings are bare: give it the usual places for Homebrew tools (ffmpeg, for Talk)
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"
        env["LANG"] = env["LANG"] ?? "en_US.UTF-8"
        let args = [python, "start.py", "--port", String(port)]
        let envList = env.map { "\($0.key)=\($0.value)" }

        var child: pid_t = 0
        let result = withCStrings(args) { argv in
            withCStrings(envList) { envp in posix_spawn(&child, python, &actions, &attributes, argv, envp) }
        }
        guard result == 0 else {
            throw SpawnError(errorDescription: "Couldn't start Python (\(String(cString: strerror(result)))).")
        }
        pid = child
        let watch = DispatchSource.makeProcessSource(identifier: child, eventMask: .exit, queue: .main)
        watch.setEventHandler { [weak self] in
            guard let self else { return }
            var status: Int32 = 0
            waitpid(child, &status, 0)
            self.pid = 0
            self.exitWatch?.cancel()
            self.exitWatch = nil
            if self.state == .running {
                self.state = .failed("AI Hub stopped. Its log is \(self.logFile.path).")
            }
        }
        watch.resume()
        exitWatch = watch
    }
}

/// A list of strings as a C argv (NULL at the end), for posix_spawn.
private func withCStrings<R>(_ strings: [String], _ body: (UnsafePointer<UnsafeMutablePointer<CChar>?>) -> R) -> R {
    var pointers: [UnsafeMutablePointer<CChar>?] = strings.map { strdup($0) }
    pointers.append(nil)
    defer { pointers.forEach { free($0) } }
    return pointers.withUnsafeBufferPointer { body($0.baseAddress!) }
}
