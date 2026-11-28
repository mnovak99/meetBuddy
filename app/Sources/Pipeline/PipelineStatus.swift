import Foundation

/// status.json in a recording folder: progress of the Python pipeline (example:
/// shared/status.example.json). The app writes `queued`, the pipeline everything after that.
nonisolated struct PipelineStatus: Codable, Equatable, Sendable {
    enum State: String, Codable, Sendable {
        case queued, transcribing, summarizing, writing, done, failed
        /// The note has the transcript only (Claude was not available); a re-run adds the summary.
        case needsSummary = "needs_summary"
    }

    static let fileName = "status.json"

    var schemaVersion = 1
    var state: State
    var updatedAt: String
    var error: String?
    var message: String?

    var isInProgress: Bool {
        [.transcribing, .summarizing, .writing].contains(state)
    }

    static func read(from folder: URL) -> PipelineStatus? {
        guard let data = try? Data(contentsOf: folder.appending(path: fileName)) else { return nil }
        return try? JSONDecoder().decode(PipelineStatus.self, from: data)
    }

    static func writeQueued(to folder: URL) throws {
        try write(PipelineStatus(state: .queued, updatedAt: RecordingMetaStore.isoString(Date())), to: folder)
    }

    static func write(_ status: PipelineStatus, to folder: URL) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        try encoder.encode(status).write(to: folder.appending(path: fileName), options: .atomic)
    }
}

/// note.json written by the pipeline next to status.json when the note exists.
nonisolated struct NoteResultFile: Codable, Equatable, Sendable {
    static let fileName = "note.json"

    var notePath: String
    var selectedFrames: [String]
    var status: String

    static func read(from folder: URL) -> NoteResultFile? {
        guard let data = try? Data(contentsOf: folder.appending(path: fileName)) else { return nil }
        return try? JSONDecoder().decode(NoteResultFile.self, from: data)
    }
}

/// Which recordings to process. Pure logic, tested without processes.
nonisolated enum PipelineQueue {
    /// At launch: recordings that were queued, interrupted while processing (the Mac was shut
    /// down) or that still wait for their summary. Recordings without status.json are older than
    /// the pipeline integration and are left alone; failed ones are retried from the menu only.
    static func shouldResume(_ status: PipelineStatus?, retrySummaries: Bool = true) -> Bool {
        guard let status else { return false }
        return status.state == .queued || status.isInProgress || (retrySummaries && status.state == .needsSummary)
    }

    /// A run in progress whose status.json has not changed for `timeout`.
    static func isStalled(_ status: PipelineStatus, now: Date, timeout: TimeInterval) -> Bool {
        guard status.isInProgress, let updated = ISO8601DateFormatter().date(from: status.updatedAt) else {
            return false
        }
        return now.timeIntervalSince(updated) > timeout
    }

    /// Recording folders to resume, oldest first (folder names start with the date).
    static func pending(in recordingsDirectory: URL, retrySummaries: Bool = true) -> [URL] {
        let folders = (try? FileManager.default.contentsOfDirectory(
            at: recordingsDirectory, includingPropertiesForKeys: nil)) ?? []
        return folders
            .filter { shouldResume(PipelineStatus.read(from: $0), retrySummaries: retrySummaries) }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
    }
}

/// How the pipeline is started. Pure, so the exact command can be tested.
nonisolated enum PipelineCommand {
    struct Invocation: Equatable {
        var executable: URL
        var arguments: [String]
        var environment: [String: String]
    }

    /// `taskpolicy -b` runs the pipeline as a background task: macOS gives it CPU and disk only
    /// when nothing more important (VS Code, Docker, the meeting itself) needs them.
    /// `force`: start over, forgetting transcript, names and summary (e.g. after vocabulary changes).
    static func make(folder: URL, config: AppConfig, environment: [String: String], force: Bool = false) -> Invocation {
        let uv = config.resolvedUVPath()
        let project = config.resolvedPipelinePath()
        let home = environment["HOME"] ?? NSHomeDirectory()

        var env = environment
        // Claude must use the logged-in subscription, never a paid API key or another backend.
        for key in environment.keys where key.hasPrefix("ANTHROPIC_") || key.hasPrefix("CLAUDE_CODE_") {
            env[key] = nil
        }
        env["VIRTUAL_ENV"] = nil
        // Apps started from the Dock or at login do not get the shell's PATH: add uv, claude, ffmpeg.
        let extra = ["\(home)/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"]
        env["PATH"] = (extra + [environment["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"]).joined(separator: ":")
        env["PYANNOTE_METRICS_ENABLED"] = "0"
        env["OMP_NUM_THREADS"] = String(config.pipelineThreads)

        // `--locked`: run exactly the versions in uv.lock (with their hashes) and fail if the lock
        // does not match pyproject.toml, instead of quietly resolving and installing new versions.
        return Invocation(
            executable: URL(filePath: "/usr/sbin/taskpolicy"),
            arguments: ["-b", uv, "run", "--locked", "--project", project, "meeting-pipeline"]
                + (force ? ["--force"] : []) + (config.debugLogging ? ["--verbose"] : [])
                + [folder.path(percentEncoded: false)],
            environment: env
        )
    }
}
