import Foundation

/// Every user-facing string goes through here, looked up in this target's resource bundle
/// (`Resources/it.lproj`). Keys are symbolic so a missing translation is visible.
func L(_ key: String.LocalizationValue) -> String {
    String(localized: key, bundle: .module)
}

/// Prints a few localized strings and exits: checks that a plain `swift build` binary finds the
/// Italian tables (used by the README and by `Scripts/make-app.sh`).
enum LocalizationSelfCheck {
    static func run() -> Int32 {
        let samples = [
            L("app.title"),
            L("engine.notFound.title"),
            L("status.errors \(1)"),
            L("status.errors \(3)"),
            L("status.warnings \(1)"),
            L("status.warnings \(2)"),
        ]
        for s in samples { print(s) }
        let missing = samples.contains { $0.contains(".") && !$0.contains(" ") }
        return missing ? 1 : 0
    }
}
