import IASBridge
import StudioKit
import SwiftUI

/// The form side of the editor. Every control reads from and writes to the YAML text through
/// `BriefEditorModel.edit`, which patches only the edited entry. Fields with an unexpected shape are
/// shown as unavailable and never rewritten.
struct BriefFormView: View {
    @Bindable var editor: BriefEditorModel
    let availablePlugins: [PluginInfo]
    let engineReady: Bool
    @State private var newRole = ""
    @State private var newVoice = ""

    private var fields: BriefFields { editor.fields }

    var body: some View {
        if !fields.isParseable {
            ContentUnavailableView {
                Label(L("form.unparseable.title"), systemImage: "exclamationmark.triangle")
            } description: {
                Text(L("form.unparseable.message"))
            }
            .help(fields.parseError ?? "")
        } else {
            Form {
                generalSection
                pluginSection
                deliverySection
                voiceSection
                musicSection
                if let error = editor.lastEditError {
                    Section {
                        Label(errorText(error), systemImage: "exclamationmark.circle")
                            .foregroundStyle(.red)
                    }
                }
            }
            .formStyle(.grouped)
        }
    }

    // MARK: Sections

    private var generalSection: some View {
        Section(L("form.section.general")) {
            textRow(L("form.name"), fields.name) { doc, v in try doc.setName(v) }
            textRow(L("form.language"), fields.language) { doc, v in try doc.setLanguage(v) }
            switch fields.mode {
            case .unavailable:
                UnavailableRow(title: L("form.mode"))
            default:
                Picker(L("form.mode"), selection: Binding(
                    get: { fields.mode.value ?? "" },
                    set: { v in editor.edit { try $0.setMode(v) } })) {
                    if fields.mode.value == nil {
                        Text(L("form.notSet")).tag("")
                    }
                    ForEach(modeOptions, id: \.self) { mode in
                        Text(modeLabel(mode)).tag(mode)
                    }
                }
            }
            switch fields.budgetEUR {
            case .unavailable:
                UnavailableRow(title: L("form.budget"))
            default:
                TextField(L("form.budget"), value: Binding(
                    get: { fields.budgetEUR.value },
                    set: { v in if let v { editor.edit { try $0.setBudgetEUR(v) } } }),
                          format: .number.precision(.fractionLength(0...2)), prompt: Text(L("form.notSet")))
            }
            switch fields.fps {
            case .unavailable:
                UnavailableRow(title: L("form.fps"))
            default:
                TextField(L("form.fps"), value: Binding(
                    get: { fields.fps.value },
                    set: { v in if let v, v > 0 { editor.edit { try $0.setFPS(v) } } }),
                          format: .number, prompt: Text(L("form.notSet")))
            }
        }
    }

    private var pluginSection: some View {
        Section(L("form.section.plugins")) {
            switch fields.plugins {
            case .unavailable:
                UnavailableRow(title: L("form.section.plugins"))
            default:
                let current = fields.plugins.value ?? []
                let known = availablePlugins.map(\.id)
                let options = known + current.filter { !known.contains($0) }
                if options.isEmpty {
                    Text(engineReady ? L("form.plugins.none") : L("form.plugins.needEngine"))
                        .foregroundStyle(.secondary)
                }
                ForEach(options, id: \.self) { id in
                    Toggle(isOn: Binding(
                        get: { current.contains(id) },
                        set: { on in
                            let updated = on ? current + [id] : current.filter { $0 != id }
                            editor.edit { try $0.setPlugins(updated) }
                        })) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: id)
                            if let info = availablePlugins.first(where: { $0.id == id }) {
                                if !info.description.isEmpty {
                                    Text(info.description).font(.caption).foregroundStyle(.secondary)
                                }
                            } else if engineReady {
                                Text(L("form.plugins.notInstalled")).font(.caption).foregroundStyle(.orange)
                            }
                        }
                    }
                }
            }
        }
    }

    private var deliverySection: some View {
        Section(L("form.section.deliveries")) {
            switch fields.deliveries {
            case .unavailable:
                UnavailableRow(title: L("form.section.deliveries"))
            default:
                let current = fields.deliveries.value ?? []
                let options = BriefVocabulary.deliveries + current.filter { !BriefVocabulary.deliveries.contains($0) }
                ForEach(options, id: \.self) { id in
                    Toggle(deliveryLabel(id), isOn: Binding(
                        get: { current.contains(id) },
                        set: { on in
                            let updated = on ? current + [id] : current.filter { $0 != id }
                            editor.edit { try $0.setDeliveries(updated) }
                        }))
                }
            }
        }
    }

    private var voiceSection: some View {
        Section(L("form.section.voices")) {
            switch fields.voices {
            case .unavailable:
                UnavailableRow(title: L("form.section.voices"))
            default:
                let voices = fields.voices.value ?? []
                ForEach(voices, id: \.role) { voice in
                    HStack {
                        TextField(voice.role, text: Binding(
                            get: { voice.voice },
                            set: { v in editor.edit { try $0.setVoice(role: voice.role, voice: v) } }),
                                  prompt: Text(L("form.voices.voicePrompt")))
                        Button {
                            editor.edit { try $0.removeVoice(role: voice.role) }
                        } label: {
                            Image(systemName: "minus.circle")
                        }
                        .buttonStyle(.borderless)
                        .accessibilityLabel(L("form.voices.remove \(voice.role)"))
                        .help(L("form.voices.remove \(voice.role)"))
                    }
                }
                HStack {
                    TextField(L("form.voices.newRole"), text: $newRole, prompt: Text(L("form.voices.rolePrompt")))
                        .labelsHidden()
                    TextField(L("form.voices.newVoice"), text: $newVoice, prompt: Text(L("form.voices.voicePrompt")))
                        .labelsHidden()
                    Button {
                        let role = newRole.trimmingCharacters(in: .whitespaces)
                        if editor.edit({ try $0.setVoice(role: role, voice: newVoice) }) {
                            newRole = ""
                            newVoice = ""
                        }
                    } label: {
                        Image(systemName: "plus.circle")
                    }
                    .buttonStyle(.borderless)
                    .accessibilityLabel(L("form.voices.add"))
                    .help(L("form.voices.add"))
                    .disabled(newRole.trimmingCharacters(in: .whitespaces).isEmpty
                              || voices.contains { $0.role == newRole.trimmingCharacters(in: .whitespaces) })
                }
            }
        }
    }

    private var musicSection: some View {
        Section(L("form.section.music")) {
            textRow(L("form.music.mood"), fields.musicMood) { doc, v in try doc.setMusicMood(v) }
            switch fields.musicGain {
            case .unavailable:
                UnavailableRow(title: L("form.music.gain"))
            default:
                TextField(L("form.music.gain"), value: Binding(
                    get: { fields.musicGain.value },
                    set: { v in if let v { editor.edit { try $0.setMusicGain(v) } } }),
                          format: .number.precision(.fractionLength(0...3)), prompt: Text(L("form.notSet")))
            }
        }
    }

    // MARK: Helpers

    @ViewBuilder
    private func textRow(_ title: String, _ field: BriefField<String>,
                         set: @escaping (inout BriefDocument, String) throws -> Void) -> some View {
        switch field {
        case .unavailable:
            UnavailableRow(title: title)
        default:
            TextField(title, text: Binding(
                get: { field.value ?? "" },
                set: { v in editor.edit { try set(&$0, v) } }), prompt: Text(L("form.notSet")))
        }
    }

    private var modeOptions: [String] {
        var options = BriefVocabulary.modes
        if let current = fields.mode.value, !options.contains(current) { options.append(current) }
        return options
    }

    private func modeLabel(_ mode: String) -> String {
        switch mode {
        case "generative": return L("mode.generative")
        case "procedural": return L("mode.procedural")
        case "asset_based": return L("mode.asset_based")
        case "hybrid": return L("mode.hybrid")
        default: return mode
        }
    }

    private func deliveryLabel(_ id: String) -> String {
        switch id {
        case "flat_2d": return L("delivery.flat_2d")
        case "stereo_3d": return L("delivery.stereo_3d")
        case "vr180": return L("delivery.vr180")
        case "vr360": return L("delivery.vr360")
        case "fulldome": return L("delivery.fulldome")
        case "spatial_video": return L("delivery.spatial_video")
        case "interactive": return L("delivery.interactive")
        default: return id
        }
    }

    private func errorText(_ error: BriefEditError) -> String {
        switch error {
        case .unparseable: return L("form.error.unparseable")
        case .unsupportedShape: return L("form.error.unsupported")
        case .invalidValue: return L("form.error.invalidValue")
        case .verificationFailed: return L("form.error.verification")
        }
    }
}

struct UnavailableRow: View {
    let title: String

    var body: some View {
        LabeledContent(title) {
            Label(L("form.unavailable"), systemImage: "lock")
                .foregroundStyle(.secondary)
        }
        .help(L("form.unavailable.help"))
    }
}
