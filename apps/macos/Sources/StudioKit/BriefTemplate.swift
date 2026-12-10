import Foundation

/// The minimal valid brief used by "Nuovo brief" (checked against the engine's `brief.validate`).
public enum BriefTemplate {
    /// A production id derived from a file name: lowercase ASCII letters, digits and dashes.
    public static func productionID(fromFileName name: String) -> String {
        let base = (name as NSString).deletingPathExtension
            .folding(options: [.diacriticInsensitive, .caseInsensitive], locale: Locale(identifier: "en_US_POSIX"))
            .lowercased()
        var id = ""
        for c in base.unicodeScalars {
            if ("a"..."z").contains(c) || ("0"..."9").contains(c) {
                id.unicodeScalars.append(c)
            } else if !id.isEmpty, !id.hasSuffix("-") {
                id += "-"
            }
        }
        while id.hasSuffix("-") { id.removeLast() }
        return id.isEmpty ? "new-production" : id
    }

    public static func text(id: String, name: String) -> String {
        """
        # New production brief
        id: \(YAMLEmitter.emit(id))
        name: \(YAMLEmitter.emit(name, preferring: .doubleQuoted))
        type: {id: short_animation, name: Animated short, requires_factual_sources: false}
        mode: hybrid
        plugins: [generic]
        language: it
        voices: {narrator: narrator-it-01}
        budget_eur: 2
        fps: 24
        deliveries: [flat_2d]
        music: {mood: calm, gain: 0.5}
        environments:
          - id: env-main
            continuity_id: env-main
            template: generic.forest_clearing
        scenes:
          - id: sc01
            name: Opening
            environment: env-main
            duration_s: 6
            narration:
              - text: "Testo della prima battuta."
            shots:
              - description: wide establishing
                camera: {type: dolly, from: [0, 2.6, 6.0], to: [0, 2.0, 4.6], target: [0, 0.8, 0], fov_deg: 55}

        """
    }
}
