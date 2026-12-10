import AppKit
import IASBridge
import StudioKit
import SwiftUI

/// Render screen: options, preflight, estimate, start, live progress, log, cancel, outcome.
struct RenderView: View {
    @Bindable var model: AppModel
    let project: ProjectSummary
    @Bindable var session: RenderSession
    @State private var confirmCancel = false
    @State private var showApproval = false

    private var brief: BriefReadiness? { model.briefReadiness(project.id) }

    var body: some View {
        Form {
            OptionsSection(session: session, briefDeliveries: brief?.deliveries ?? [],
                           keyIsSet: model.engine.keyIsSet)
            if let brief {
                PreflightSection(model: model, project: project, issues: session.preflight(brief))
            }
            EstimateSection(session: session, refresh: { if let brief { session.refreshEstimate(brief) } })
            Section {
                HStack {
                    if session.settings.choosesPaid {
                        // Paid: the sheet shows the estimate and holds the only "Approva e spendi".
                        Button {
                            showApproval = true
                        } label: {
                            Label(L("render.paid.review"), systemImage: "eurosign.circle")
                                .frame(minWidth: 180)
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.large)
                        .disabled(session.phase.isActive || model.render.hasActiveRun
                                  || model.engine.renderService == nil)
                    } else {
                        Button {
                            guard let brief else { return }
                            Task { await session.start(brief) }
                        } label: {
                            Label(L("render.start"), systemImage: "play.fill")
                                .frame(minWidth: 180)
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.large)
                        .keyboardShortcut("r", modifiers: .command)
                        .disabled(brief.map { !session.canStart($0) } ?? true)
                    }
                    if session.phase.isActive {
                        Button(role: .destructive) { confirmCancel = true } label: {
                            Label(L("render.cancel"), systemImage: "stop.fill")
                        }
                        .controlSize(.large)
                        .disabled(session.phase == .cancelling || session.runID == nil)
                    }
                    Spacer()
                    PhaseLabel(phase: session.phase)
                }
            }
            if session.runID != nil || session.phase.isActive {
                ProgressSection(session: session)
                LogSection(session: session)
            }
            OutcomeSection(model: model, session: session)
        }
        .formStyle(.grouped)
        .navigationSubtitle(project.url.lastPathComponent)
        .task(id: EstimateKey(settings: session.settings, dirty: brief?.hasUnsavedChanges ?? true,
                              ready: model.engine.renderService != nil, busy: model.render.hasActiveRun)) {
            if let brief, !session.phase.isActive { session.refreshEstimate(brief) }
        }
        .confirmationDialog(L("render.cancel.confirm.title"), isPresented: $confirmCancel) {
            Button(L("render.cancel.confirm.action"), role: .destructive) { Task { await session.cancel() } }
            Button(L("render.cancel.confirm.keep"), role: .cancel) {}
        } message: {
            Text(session.isPaidRun ? L("render.cancel.confirm.paidMessage") : L("render.cancel.confirm.message"))
        }
        .sheet(isPresented: $showApproval) {
            ApprovalSheet(model: model, project: project, session: session)
        }
    }

    private struct EstimateKey: Equatable {
        var settings: RenderSettings
        var dirty: Bool
        var ready: Bool
        var busy: Bool
    }
}

private struct OptionsSection: View {
    @Bindable var session: RenderSession
    let briefDeliveries: [String]
    let keyIsSet: Bool

    var body: some View {
        Section(L("render.options")) {
            Picker(L("render.destination"), selection: Binding(get: { session.settings.gpu },
                                                               set: { session.settings.setGPU($0) })) {
                Text(L("render.destination.local")).tag(RenderDestination.local)
                Text(L("render.destination.runpod")).tag(RenderDestination.runpod)
                    .selectionDisabled(!session.runpodRenderAvailable)
            }
            .disabled(session.phase.isActive)
            Picker(L("render.audio"), selection: $session.settings.audio) {
                Text(L("render.audio.local")).tag(AudioDestination.local)
                Text(L("render.audio.runpod")).tag(AudioDestination.runpod)
                    .selectionDisabled(!session.runpodAudioAvailable)
            }
            .disabled(session.phase.isActive)
            if !session.runpodRenderAvailable || !session.runpodAudioAvailable {
                Text(keyIsSet ? L("render.runpod.unavailable") : L("render.runpod.noKey"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Picker(L("render.quality"), selection: Binding(get: { session.settings.quality },
                                                           set: { session.settings.setQuality($0) })) {
                Text(L("render.quality.preview")).tag(RunQuality.preview)
                    .selectionDisabled(session.settings.gpu == .runpod)
                Text(session.settings.gpu == .runpod ? L("render.quality.draftRunPod") : L("render.quality.draft"))
                    .tag(RunQuality.draft)
                Text(L("render.quality.cinematic")).tag(RunQuality.cinematic)
                    .selectionDisabled(!session.runpodRenderAvailable)
            }
            .disabled(session.phase.isActive)
            if session.settings.quality == .cinematic {
                Text(L("render.quality.cinematic.note")).font(.caption).foregroundStyle(.secondary)
            }
            Picker(L("render.preset"), selection: Binding(get: { session.settings.preset },
                                                          set: { session.settings.apply($0) })) {
                Text(L("render.preset.quick")).tag(RenderPreset.quick)
                Text(L("render.preset.full")).tag(RenderPreset.full)
                Text(L("render.preset.custom")).tag(RenderPreset.custom)
            }
            .pickerStyle(.segmented)
            .disabled(session.phase.isActive)
            if session.settings.preset == .custom {
                LabeledContent(L("render.scale")) {
                    HStack {
                        Slider(value: $session.settings.scale, in: 0.1...1.0, step: 0.05)
                            .frame(width: 180)
                        Text(verbatim: "\(Int((session.settings.scale * 100).rounded())) %")
                            .monospacedDigit()
                            .frame(width: 50, alignment: .trailing)
                    }
                }
                Picker(L("render.fps"), selection: $session.settings.fps) {
                    Text(L("render.fps.brief")).tag(Int?.none)
                    ForEach([1, 2, 6, 12, 24, 30], id: \.self) { Text(verbatim: "\($0)").tag(Int?.some($0)) }
                }
                if session.settings.quality == .preview {
                    Stepper(value: $session.settings.aa, in: 1...4) {
                        LabeledContent(L("render.aa"), value: "\(session.settings.aa)×\(session.settings.aa)")
                    }
                }
            } else {
                LabeledContent(L("render.presetValues")) {
                    Text(presetSummary).foregroundStyle(.secondary)
                }
            }
            LabeledContent(L("render.deliveries")) {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(formats, id: \.self) { format in
                        Toggle(DeliveryName.of(format), isOn: Binding(
                            get: { session.settings.deliveries.contains(format) },
                            set: { on in
                                if on {
                                    session.settings.deliveries.append(format)
                                } else {
                                    session.settings.deliveries.removeAll { $0 == format }
                                }
                            }))
                    }
                }
                .disabled(session.phase.isActive)
            }
        }
    }

    private var formats: [String] {
        var list = ["flat_2d"]
        for f in briefDeliveries where !list.contains(f) { list.append(f) }
        return list
    }

    private var presetSummary: String {
        let s = session.settings
        let fps = s.fps.map { L("render.fpsValue \(String($0))") } ?? L("render.fps.brief")
        var parts = [L("render.scaleValue \(String(Int((s.scale * 100).rounded())))"), fps]
        if s.quality == .preview { parts.append(L("render.aaValue \(String(s.aa))")) }
        return parts.joined(separator: " · ")
    }
}

enum DeliveryName {
    static func of(_ format: String) -> String {
        switch format {
        case "flat_2d": return L("delivery.flat_2d")
        case "stereo_3d": return L("delivery.stereo_3d")
        case "vr180": return L("delivery.vr180")
        case "vr360": return L("delivery.vr360")
        case "fulldome": return L("delivery.fulldome")
        case "spatial_video": return L("delivery.spatial_video")
        case "interactive": return L("delivery.interactive")
        default: return format
        }
    }
}

private struct PreflightSection: View {
    @Bindable var model: AppModel
    let project: ProjectSummary
    let issues: [PreflightIssue]

    var body: some View {
        if !issues.isEmpty {
            Section(L("render.preflight")) {
                ForEach(issues, id: \.self) { issue in
                    HStack(alignment: .firstTextBaseline) {
                        Image(systemName: issue.isBlocking ? "exclamationmark.triangle.fill" : "info.circle")
                            .foregroundStyle(issue.isBlocking ? .orange : .secondary)
                            .accessibilityHidden(true)
                        Text(text(issue))
                        Spacer()
                        switch issue {
                        case .briefUnsaved:
                            Button(L("render.preflight.save")) { model.save(project.id) }
                        case .briefInvalid:
                            Button(L("render.preflight.showBrief")) { model.detailTab = .brief }
                        case .ffmpegMissing, .blenderMissing:
                            SettingsLink { Text(L("render.preflight.settings")) }
                        default:
                            EmptyView()
                        }
                    }
                }
            }
        }
    }

    private func text(_ issue: PreflightIssue) -> String {
        switch issue {
        case .engineNotReady: return L("render.preflight.engine")
        case .briefUnsaved: return L("render.preflight.unsaved")
        case .briefInvalid(let errors): return L("render.preflight.invalid \(String(errors))")
        case .briefNotValidated: return L("render.preflight.notValidated")
        case .ffmpegMissing: return L("render.preflight.ffmpeg")
        case .blenderMissing: return L("render.preflight.blender")
        case .otherRunActive(let runID): return L("render.preflight.otherRun \(runID ?? "")")
        case .noDeliveries: return L("render.preflight.noDeliveries")
        }
    }
}

private struct EstimateSection: View {
    let session: RenderSession
    let refresh: () -> Void

    var body: some View {
        Section(L("render.estimate")) {
            if session.isEstimating {
                HStack {
                    ProgressView().controlSize(.small)
                    Text(L("render.estimate.running"))
                }
            } else if let e = session.estimate {
                LabeledContent(L("render.estimate.cost")) {
                    if e.spendsMoney {
                        Text(L("render.estimate.paid \(Format.eurPrecise(e.totalEUR))")).foregroundStyle(.orange)
                    } else {
                        Text(L("render.estimate.free \(Format.eur(0))"))
                    }
                }
                if e.spendsMoney {
                    ForEach(EstimateRows.rows(e), id: \.name) { row in
                        LabeledContent(row.label, value: row.value)
                    }
                    if e.audioUncalibrated {
                        Text(L("approval.uncalibrated")).font(.caption).foregroundStyle(.orange)
                    }
                }
                if let frames = e.frames {
                    LabeledContent(L("render.estimate.frames"),
                                   value: e.fps.map { L("render.estimate.framesValue \(String(frames)) \(String($0))") }
                                       ?? String(frames))
                }
                if let spent = e.monthSpentEUR, let cap = e.monthlyCapEUR {
                    LabeledContent(L("render.estimate.month"),
                                   value: L("render.estimate.monthValue \(Format.eur(spent)) \(Format.eur(cap))"))
                }
            } else if let error = session.estimateError {
                Text(L("render.estimate.failed")).foregroundStyle(.orange)
                Text(error).font(.caption.monospaced()).foregroundStyle(.secondary).textSelection(.enabled)
            } else {
                Text(L("render.estimate.none")).foregroundStyle(.secondary)
            }
            Button(L("render.estimate.refresh"), action: refresh)
                .disabled(session.isEstimating || session.phase.isActive)
        }
    }
}

private struct PhaseLabel: View {
    let phase: RenderSession.Phase

    var body: some View {
        switch phase {
        case .idle: EmptyView()
        case .estimating: Label(L("render.phase.estimating"), systemImage: "hourglass")
        case .starting: Label(L("render.phase.starting"), systemImage: "hourglass")
        case .running: Label(L("render.phase.running"), systemImage: "gearshape.2")
        case .cancelling: Label(L("render.phase.cancelling"), systemImage: "stop.circle")
        case .finished(let state): OutcomeLabel(state: state)
        case .failed: Label(L("render.phase.failed"), systemImage: "xmark.octagon.fill").foregroundStyle(.red)
        }
    }
}

struct OutcomeLabel: View {
    let state: RunState

    var body: some View {
        switch state {
        case .passed: Label(L("render.outcome.passed"), systemImage: "checkmark.circle.fill").foregroundStyle(.green)
        case .failed: Label(L("render.outcome.failed"), systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange)
        case .blocked: Label(L("render.outcome.blocked"), systemImage: "hand.raised.fill").foregroundStyle(.orange)
        case .cancelled: Label(L("render.outcome.cancelled"), systemImage: "stop.circle").foregroundStyle(.secondary)
        case .running, .cancelling: Label(L("render.phase.running"), systemImage: "gearshape.2")
        default: Label(L("render.outcome.error"), systemImage: "xmark.octagon.fill").foregroundStyle(.red)
        }
    }
}

private struct ProgressSection: View {
    let session: RenderSession

    var body: some View {
        Section(L("render.progress")) {
            HStack(alignment: .top, spacing: 16) {
                VStack(alignment: .leading, spacing: 6) {
                    if let fraction = session.overallFraction {
                        ProgressView(value: fraction)
                    } else {
                        ProgressView().progressViewStyle(.linear)
                    }
                    HStack {
                        if session.framesTotal > 0 {
                            Text(L("render.progress.frames \(String(session.framesDone)) \(String(session.framesTotal))"))
                                .monospacedDigit()
                        } else if session.phase.isActive {
                            Text(L("render.progress.preparing"))
                        }
                        Spacer()
                        if let eta = session.eta, session.phase.isActive {
                            Text(L("render.progress.eta \(Format.duration(eta))")).monospacedDigit()
                        }
                    }
                    .font(.callout)
                    .foregroundStyle(.secondary)
                }
                if let frame = session.latestFrame {
                    FrameThumbnail(url: frame)
                }
            }
            if !session.jobs.isEmpty {
                DisclosureGroup(L("render.progress.jobs \(String(session.jobs.count))")) {
                    ForEach(session.jobs) { job in
                        HStack {
                            Text(job.jobID).font(.caption.monospaced()).lineLimit(1).truncationMode(.middle)
                            Spacer()
                            Text(verbatim: "\(job.framesDone)/\(job.framesTotal)").monospacedDigit().font(.caption)
                            ProgressView(value: job.fraction).frame(width: 120)
                        }
                    }
                }
            }
            DisclosureGroup(L("render.progress.stages \(String(session.stages.count))")) {
                ForEach(session.stages) { stage in
                    HStack {
                        StageIcon(status: stage.status)
                        Text(stage.name).font(.caption.monospaced())
                        Spacer()
                        if let error = stage.error {
                            Text(error).font(.caption).foregroundStyle(.red).lineLimit(1)
                        }
                    }
                }
            }
        }
    }
}

private struct StageIcon: View {
    let status: StageProgress.Status

    var body: some View {
        switch status {
        case .started: Image(systemName: "circle.dotted").foregroundStyle(.blue).help(L("render.stage.started"))
        case .computed: Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).help(L("render.stage.computed"))
        case .cached: Image(systemName: "arrow.triangle.2.circlepath.circle").foregroundStyle(.secondary).help(L("render.stage.cached"))
        case .failed: Image(systemName: "xmark.circle.fill").foregroundStyle(.red).help(L("render.stage.failed"))
        case .other(let s): Image(systemName: "questionmark.circle").help(s)
        }
    }
}

/// The last rendered frame (1.2.0). Reloaded when the path changes.
private struct FrameThumbnail: View {
    let url: URL
    @State private var image: NSImage?

    var body: some View {
        Group {
            if let image {
                Image(nsImage: image).resizable().aspectRatio(contentMode: .fit)
            } else {
                Rectangle().fill(.quaternary)
            }
        }
        .frame(width: 192, height: 108)
        .clipShape(RoundedRectangle(cornerRadius: 4))
        .accessibilityLabel(L("render.progress.latestFrame"))
        .task(id: url) { image = NSImage(contentsOf: url) ?? image }
    }
}

private struct LogSection: View {
    let session: RenderSession

    var body: some View {
        Section {
            DisclosureGroup(L("render.log")) {
                if session.logAvailable {
                    ScrollView {
                        Text(session.logText ?? "")
                            .font(.caption.monospaced())
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .defaultScrollAnchor(.bottom)
                    .frame(height: 180)
                } else {
                    Text(L("render.log.unavailable")).foregroundStyle(.secondary)
                }
            }
        }
    }
}

private struct OutcomeSection: View {
    @Bindable var model: AppModel
    let session: RenderSession

    var body: some View {
        switch session.phase {
        case .finished(let state):
            Section(L("render.outcome")) {
                OutcomeLabel(state: state).font(.headline)
                if let message = session.finishedMessage {
                    Text(message).textSelection(.enabled)
                }
                ForEach(Array(session.issues.enumerated()), id: \.offset) { _, issue in
                    QAIssueRow(issue: issue)
                }
                if let archive = session.archivePath {
                    LabeledContent(L("render.outcome.archive")) {
                        Button(archive) { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: archive)]) }
                            .buttonStyle(.link)
                    }
                }
                if state == .passed {
                    Button(L("render.outcome.showOutput")) { model.detailTab = .output }
                } else if session.isPaidRun {
                    Text(L("render.paid.newApproval")).font(.caption).foregroundStyle(.secondary)
                }
            }
        case .failed(let failure):
            Section(L("render.outcome")) {
                Label(FailureText.text(failure), systemImage: "xmark.octagon.fill").foregroundStyle(.red)
                if let detail = failure.detail {
                    Text(detail).font(.caption.monospaced()).textSelection(.enabled)
                }
                if session.isPaidRun || failure == .approvalStale {
                    Text(L("render.paid.newApproval")).font(.caption).foregroundStyle(.secondary)
                }
            }
        default:
            EmptyView()
        }
        if let remote = session.remoteOutcome {
            RemoteOutcomeSection(remote: remote)
        }
    }
}

/// Italian messages of the run failures (keys from `RenderFailure.messageKey`).
enum FailureText {
    static func text(_ failure: RenderFailure) -> String {
        switch failure {
        case .runActive(let runID): return L("render.failure.runActive \(runID ?? "?")")
        case .approvalExceeded(let total?):
            return L("render.failure.approvalExceeded") + " " + L("render.failure.newTotal \(Format.eurPrecise(total))")
        case .notConfigured(let missing, _) where !missing.isEmpty:
            return L("render.failure.notConfigured.missing \(settingNames(missing))")
        default: return L(String.LocalizationValue(failure.messageKey))
        }
    }

    /// Italian names of the settings behind engine variables ("Chiave API, Endpoint render"); a
    /// variable the app does not know is shown as is.
    static func settingNames(_ variables: [String]) -> String {
        variables.map { v in RunPodVariables.settingKey(v).map { L(String.LocalizationValue($0)) } ?? v }
            .joined(separator: ", ")
    }
}

/// `run.finished.remote`: what the remote cancel stopped and billed.
private struct RemoteOutcomeSection: View {
    let remote: RemoteCancelOutcome

    var body: some View {
        Section(L("remote.title")) {
            if remote.cancelled.isEmpty && remote.notCancelled.isEmpty {
                Text(L("remote.nothing")).foregroundStyle(.secondary)
            }
            ForEach(Array(remote.cancelled.enumerated()), id: \.offset) { _, job in
                LabeledContent(L("remote.cancelled \(job.kind)")) {
                    Text(L("remote.billed \(Format.eurPrecise(job.costEUR ?? 0)) \(Format.number(Double(job.billedMS ?? 0) / 1000))"))
                }
            }
            ForEach(Array(remote.notCancelled.enumerated()), id: \.offset) { _, job in
                VStack(alignment: .leading) {
                    Text(L("remote.notCancelled \(job.kind)")).foregroundStyle(.orange)
                    if let error = job.error { Text(error).font(.caption.monospaced()).foregroundStyle(.secondary) }
                }
            }
            if let settled = remote.settledEUR {
                LabeledContent(L("remote.settled"), value: Format.eurPrecise(settled))
            }
        }
    }
}

struct QAIssueRow: View {
    let issue: QAIssue

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: icon).foregroundStyle(color).accessibilityLabel(issue.severity)
            VStack(alignment: .leading, spacing: 2) {
                Text(issue.message).textSelection(.enabled)
                Text([issue.code, issue.subject, issue.origin].compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private var icon: String {
        switch issue.severity {
        case "error": return "xmark.octagon.fill"
        case "warning": return "exclamationmark.triangle.fill"
        default: return "info.circle.fill"
        }
    }

    private var color: Color {
        switch issue.severity {
        case "error": return .red
        case "warning": return .yellow
        default: return .blue
        }
    }
}
