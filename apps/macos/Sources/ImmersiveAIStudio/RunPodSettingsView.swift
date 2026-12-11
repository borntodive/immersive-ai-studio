import IASBridge
import StudioKit
import SwiftUI

/// Settings section "RunPod": the key (only "impostata / non impostata" is ever shown), endpoints,
/// prices and monthly cap (in `settings.json`), and the status of the endpoints from `runpod.status`.
/// Every change restarts the engine, never while a run is active.
struct RunPodSettingsSection: View {
    @Bindable var model: AppModel
    @State private var newKey = ""
    @State private var draft = RunPodDraft()
    @State private var confirmRemove = false

    private var engine: EngineSession { model.engine }
    private var locked: Bool { model.hasActiveRun }

    var body: some View {
        Section(L("settings.runpod.section")) {
            LabeledContent(L("settings.runpod.key")) {
                if engine.keyIsSet {
                    Label(L("settings.runpod.key.set"), systemImage: "key.fill").foregroundStyle(.primary)
                } else {
                    Label(L("settings.runpod.key.notSet"), systemImage: "key").foregroundStyle(.secondary)
                }
            }
            // Modifiers on one concrete row, not on the Section (which may apply them per row).
            .onAppear { draft = RunPodDraft(engine.settings.runpod) }
            .onChange(of: engine.settings.runpod) { _, new in draft = RunPodDraft(new) }
            .confirmationDialog(L("settings.runpod.key.removeConfirm"), isPresented: $confirmRemove) {
                Button(L("settings.runpod.key.remove"), role: .destructive) { Task { await model.removeRunPodKey() } }
            }
            HStack {
                SecureField(engine.keyIsSet ? L("settings.runpod.key.replacePrompt") : L("settings.runpod.key.prompt"),
                            text: $newKey)
                    .textContentType(.password)
                Button(engine.keyIsSet ? L("settings.runpod.key.replace") : L("settings.runpod.key.save")) {
                    let key = newKey
                    newKey = ""  // the field never keeps the value
                    Task { await model.setRunPodKey(key) }
                }
                .disabled(newKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                Button(L("settings.runpod.key.remove"), role: .destructive) { confirmRemove = true }
                    .disabled(!engine.keyIsSet)
            }
            .disabled(locked)
            Text(L("settings.runpod.key.where")).font(.caption).foregroundStyle(.secondary)

            TextField(L("settings.runpod.renderEndpoint"), text: $draft.renderEndpoint)
            TextField(L("settings.runpod.audioEndpoint"), text: $draft.audioEndpoint)
            TextField(L("settings.runpod.renderPrice"), text: $draft.renderPrice)
            TextField(L("settings.runpod.audioPrice"), text: $draft.audioPrice)
            TextField(L("settings.runpod.cap"), text: $draft.cap)
            if let problem = draft.problem {
                Text(problem).font(.caption).foregroundStyle(.orange)
            }
            HStack {
                Text(L("settings.runpod.restartNote")).font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button(L("settings.runpod.apply")) {
                    guard let parsed = draft.parsed else { return }
                    Task { await model.setRunPodSettings(parsed) }
                }
                .disabled(draft.parsed == nil || draft.parsed == engine.settings.runpod)
            }
            .disabled(locked)
            if locked {
                Text(L("settings.runActive")).font(.caption).foregroundStyle(.secondary)
            }
        }

        RunPodStatusSection(model: model)
    }
}

/// The text fields of the RunPod settings, parsed with Italian or dot decimals.
struct RunPodDraft: Equatable {
    var renderEndpoint = ""
    var audioEndpoint = ""
    var renderPrice = ""
    var audioPrice = ""
    var cap = String(Int(RunPodSettings.defaultMonthlyCapEUR))

    init() {}

    init(_ s: RunPodSettings) {
        renderEndpoint = s.renderEndpoint ?? ""
        audioEndpoint = s.audioEndpoint ?? ""
        renderPrice = s.renderEURPerSecond.map { String($0) } ?? ""
        audioPrice = s.audioEURPerSecond.map { String($0) } ?? ""
        cap = String(s.monthlyCapEUR)
    }

    private static func number(_ text: String) -> Double?? {
        let t = text.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: ",", with: ".")
        if t.isEmpty { return .some(nil) }
        guard let v = Double(t), v.isFinite, v >= 0 else { return nil }
        return .some(v)
    }

    private static func endpoint(_ text: String) -> String?? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty { return .some(nil) }
        return RunPodSettings.isValidEndpointID(t) ? .some(t) : nil
    }

    var parsed: RunPodSettings? {
        guard let render = Self.endpoint(renderEndpoint), let audio = Self.endpoint(audioEndpoint),
              let rp = Self.number(renderPrice), let ap = Self.number(audioPrice),
              let capValue = Self.number(cap), let capNumber = capValue else { return nil }
        return RunPodSettings(renderEndpoint: render, audioEndpoint: audio, renderEURPerSecond: rp,
                              audioEURPerSecond: ap, monthlyCapEUR: capNumber)
    }

    var problem: String? {
        if Self.endpoint(renderEndpoint) == nil || Self.endpoint(audioEndpoint) == nil {
            return L("settings.runpod.badEndpoint")
        }
        if parsed == nil { return L("settings.runpod.badNumber") }
        return nil
    }
}

/// Health of the two endpoints, read only when the panel opens or on "Verifica".
private struct RunPodStatusSection: View {
    @Bindable var model: AppModel

    var body: some View {
        Section(L("settings.runpod.status")) {
            switch model.engine.runpodStatus {
            case .idle:
                Text(L("settings.runpod.status.idle")).foregroundStyle(.secondary)
            case .loading:
                HStack {
                    ProgressView().controlSize(.small)
                    Text(L("settings.runpod.status.loading"))
                }
            case .unsupported:
                Text(L("settings.runpod.status.unsupported")).foregroundStyle(.secondary)
            case .failed(let detail):
                Text(L("settings.runpod.status.failed")).foregroundStyle(.orange)
                Text(detail).font(.caption.monospaced()).textSelection(.enabled)
            case .loaded(let status):
                LabeledContent(L("settings.runpod.status.key"),
                               value: status.key ? L("settings.runpod.key.set") : L("settings.runpod.key.notSet"))
                EndpointRows(title: L("settings.runpod.status.render"), endpoint: status.render)
                EndpointRows(title: L("settings.runpod.status.audio"), endpoint: status.audio)
            }
            Button(L("settings.runpod.status.check")) { Task { await model.engine.refreshRunPodStatus() } }
                .disabled(model.engine.renderService == nil || model.engine.runpodStatus == .loading)
                .task { await model.engine.refreshRunPodStatus() }  // once, when the panel opens
        }
    }

    private struct EndpointRows: View {
        let title: String
        let endpoint: RunPodEndpointStatus?

        var body: some View {
            LabeledContent(title) {
                VStack(alignment: .trailing, spacing: 2) {
                    health
                    freshness
                    if let image = endpoint?.image {
                        Text(image).font(.caption.monospaced()).foregroundStyle(.secondary).lineLimit(1)
                            .truncationMode(.middle)
                    }
                }
            }
        }

        @ViewBuilder private var health: some View {
            if let e = endpoint, e.configured, let h = e.health {
                switch h.status {
                case "ok":
                    let w = h.workers ?? .init()
                    let j = h.jobs ?? .init()
                    Label(L("settings.runpod.health.ok \(String(w.idle)) \(String(w.running)) \(String(j.inQueue))"),
                          systemImage: "checkmark.circle.fill").foregroundStyle(.green)
                case "not_configured":
                    notConfigured(h.error)
                default:
                    Label(L("settings.runpod.health.error \(h.error ?? "?")"), systemImage: "xmark.octagon.fill")
                        .foregroundStyle(.red)
                }
            } else {
                notConfigured(endpoint?.health?.error)
            }
        }

        /// "non configurato", with the settings still missing when the engine says which
        /// (`health.error` = "missing RUNPOD_API_KEY, IAS_RUNPOD_ENDPOINT").
        private func notConfigured(_ error: String?) -> some View {
            let missing = RunPodVariables.missing(inHealthError: error)
            let text = missing.isEmpty ? L("settings.runpod.health.notConfigured")
                : L("settings.runpod.health.missing \(FailureText.settingNames(missing))")
            return Label(text, systemImage: "minus.circle").foregroundStyle(.secondary)
        }

        @ViewBuilder private var freshness: some View {
            switch endpoint?.fresh {
            case true?:
                Label(L("settings.runpod.fresh.yes"), systemImage: "checkmark.seal").foregroundStyle(.green)
            case false?:
                Label(L("settings.runpod.fresh.no \(endpoint?.freshDetail ?? "")"), systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.orange)
            case nil:
                // Never green by default: an unknown freshness is shown as such.
                Label(L("settings.runpod.fresh.unknown \(endpoint?.freshDetail ?? "")"), systemImage: "questionmark.circle")
                    .foregroundStyle(.secondary)
            }
        }
    }
}
