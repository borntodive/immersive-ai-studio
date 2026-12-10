import Foundation

/// The environment of the engine child and the external tools it needs.
///
/// Launched from the Finder the app gets a minimal `PATH` (no Homebrew), while the engine finds
/// `ffmpeg`, `ffprobe` and `say` through `PATH` and Blender through `IAS_BLENDER` (or `blender` on
/// `PATH`). The builder adds the usual Homebrew folders and the detected Blender, and keeps
/// stripping every RunPod variable (`EngineLocator.childEnvironment`).
public enum EngineEnvironment {
    /// Folders appended to `PATH` when missing (Apple silicon and Intel Homebrew).
    public static let extraPathFolders = ["/opt/homebrew/bin", "/usr/local/bin"]
    /// `PATH` used when the parent has none.
    public static let fallbackPath = "/usr/bin:/bin:/usr/sbin:/sbin"

    /// The child environment: the parent's without RunPod variables, `PATH` extended (no duplicates,
    /// existing order kept) and `IAS_BLENDER` set to `blender` when given.
    public static func build(from parent: [String: String], blender: URL?) -> [String: String] {
        var env = EngineLocator.childEnvironment(from: parent)
        env["PATH"] = extendedPath(env["PATH"])
        if let blender { env["IAS_BLENDER"] = blender.path }
        return env
    }

    public static func extendedPath(_ path: String?) -> String {
        let base = (path?.isEmpty == false ? path! : fallbackPath)
        var seen = Set<String>()
        var parts: [String] = []
        for part in base.split(separator: ":", omittingEmptySubsequences: true).map(String.init) + extraPathFolders
        where seen.insert(part).inserted {
            parts.append(part)
        }
        return parts.joined(separator: ":")
    }

    /// The first executable named `name` in the `PATH` of `environment`.
    public static func which(_ name: String, environment: [String: String],
                             fileManager: FileManager = .default) -> URL? {
        for folder in (environment["PATH"] ?? "").split(separator: ":", omittingEmptySubsequences: true) {
            let url = URL(fileURLWithPath: String(folder), isDirectory: true).appendingPathComponent(name)
            if EngineLocator.isExecutableFile(url, fileManager: fileManager) { return url }
        }
        return nil
    }
}

/// Finds Blender. Order: the path chosen in the settings, `IAS_BLENDER` of the app's environment,
/// `/Applications/Blender.app`, `~/Applications/Blender.app`. Unusable candidates are skipped.
public enum BlenderLocator {
    public static let bundleExecutable = "Blender.app/Contents/MacOS/Blender"

    public static func locate(configured: URL?, environment: [String: String] = ProcessInfo.processInfo.environment,
                              home: URL = FileManager.default.homeDirectoryForCurrentUser,
                              applications: URL = URL(fileURLWithPath: "/Applications", isDirectory: true),
                              fileManager: FileManager = .default) -> URL? {
        var candidates: [URL] = []
        if let configured { candidates.append(configured) }
        if let path = environment["IAS_BLENDER"], !path.isEmpty {
            candidates.append(URL(fileURLWithPath: (path as NSString).expandingTildeInPath))
        }
        candidates.append(applications.appendingPathComponent(bundleExecutable))
        candidates.append(home.appendingPathComponent("Applications", isDirectory: true)
            .appendingPathComponent(bundleExecutable))
        return candidates.first { EngineLocator.isExecutableFile($0, fileManager: fileManager) }
    }

    /// A chosen `Blender.app` bundle becomes its executable.
    public static func executable(forChoice url: URL) -> URL {
        url.pathExtension == "app" ? url.appendingPathComponent("Contents/MacOS/Blender") : url
    }
}

/// Whether the tools the engine needs are reachable with a given child environment.
public struct ToolReport: Sendable, Equatable {
    public var ffmpeg: URL?
    public var ffprobe: URL?
    /// `IAS_BLENDER` when executable, else `blender` on `PATH`.
    public var blender: URL?

    public init(ffmpeg: URL? = nil, ffprobe: URL? = nil, blender: URL? = nil) {
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self.blender = blender
    }

    /// Every run needs ffmpeg and ffprobe (audio mix and export).
    public var hasFFmpeg: Bool { ffmpeg != nil && ffprobe != nil }
    /// Draft renders need Blender.
    public var hasBlender: Bool { blender != nil }

    public static func check(environment: [String: String], fileManager: FileManager = .default) -> ToolReport {
        var blender: URL?
        if let path = environment["IAS_BLENDER"], !path.isEmpty {
            let url = URL(fileURLWithPath: path)
            if EngineLocator.isExecutableFile(url, fileManager: fileManager) { blender = url }
        }
        return ToolReport(ffmpeg: EngineEnvironment.which("ffmpeg", environment: environment, fileManager: fileManager),
                          ffprobe: EngineEnvironment.which("ffprobe", environment: environment, fileManager: fileManager),
                          blender: blender ?? EngineEnvironment.which("blender", environment: environment,
                                                                      fileManager: fileManager))
    }
}
