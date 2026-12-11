import IASBridge

/// Engine variables of RunPod and the settings that provide them (the engine names variables, the
/// user sees settings).
public enum RunPodVariables {
    static let order = ["RUNPOD_API_KEY", "IAS_RUNPOD_ENDPOINT", "IAS_RUNPOD_AUDIO_ENDPOINT"]

    /// Key of the Italian name of the setting behind `variable`; nil for a variable the app does not know.
    public static func settingKey(_ variable: String) -> String? {
        switch variable {
        case "RUNPOD_API_KEY": return "settings.runpod.key"
        case "IAS_RUNPOD_ENDPOINT": return "settings.runpod.renderEndpoint"
        case "IAS_RUNPOD_AUDIO_ENDPOINT": return "settings.runpod.audioEndpoint"
        case "IAS_RUNPOD_EUR_PER_S": return "settings.runpod.renderPrice"
        case "IAS_RUNPOD_AUDIO_EUR_PER_S": return "settings.runpod.audioPrice"
        default: return nil
        }
    }

    /// The variables of `not_configured` `data.missing` (`{"render": [...], "voice": [...]}`), each once:
    /// known ones in settings order, unknown ones after them, sorted.
    public static func missing(in data: JSONValue?) -> [String] {
        guard case .object(let byComponent)? = data?["missing"] else { return [] }
        var names = Set<String>()
        for case .array(let list) in byComponent.values {
            for case .string(let name) in list { names.insert(name) }
        }
        return ordered(names)
    }

    /// The variables of a `runpod.status` `health.error` such as "missing RUNPOD_API_KEY, IAS_RUNPOD_ENDPOINT".
    public static func missing(inHealthError error: String?) -> [String] {
        guard let error, error.hasPrefix("missing ") else { return [] }
        let names = error.dropFirst("missing ".count).split(separator: ",")
            .map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        return ordered(Set(names))
    }

    private static func ordered(_ names: Set<String>) -> [String] {
        order.filter(names.contains) + names.subtracting(order).sorted()
    }
}
