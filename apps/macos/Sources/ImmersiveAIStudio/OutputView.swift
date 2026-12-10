import AVKit
import AppKit
import IASBridge
import StudioKit
import SwiftUI

/// Output screen: player for the flat 2D video, other formats, QA report, manifest, credits, versions.
struct OutputView: View {
    @Bindable var model: AppModel
    let project: ProjectSummary
    let session: RenderSession

    var body: some View {
        content
            .navigationSubtitle(project.url.lastPathComponent)
            .task(id: model.engine.renderService != nil) { await session.loadLatestOutputs() }
    }

    @ViewBuilder private var content: some View {
        switch session.output.state {
        case .empty:
            ContentUnavailableView {
                Label(L("output.empty.title"), systemImage: "film")
            } description: {
                Text(model.engine.capabilities.contains(BridgeCapability.runsList)
                     ? L("output.empty.message") : L("output.empty.messageThisSession"))
            } actions: {
                Button(L("output.empty.goRender")) { model.detailTab = .render }
            }
        case .loading:
            ProgressView(L("output.loading"))
        case .failed(let message):
            ContentUnavailableView {
                Label(L("output.failed"), systemImage: "exclamationmark.triangle")
            } description: {
                Text(message)
            }
        case .loaded(let summary):
            OutputContent(summary: summary, versions: session.output.versions)
        }
    }
}

private struct OutputContent: View {
    let summary: RunOutputSummary
    let versions: [ArchiveRef]
    @State private var player: AVPlayer?

    var body: some View {
        HSplitView {
            VStack(spacing: 0) {
                if let video = summary.flatVideo {
                    PlayerView(player: player)
                        .task(id: video) { player = AVPlayer(url: video) }
                        .onDisappear { player?.pause() }
                } else {
                    ContentUnavailableView(L("output.noFlat"), systemImage: "film.stack",
                                           description: Text(L("output.noFlat.message")))
                }
            }
            .frame(minWidth: 420, maxWidth: .infinity, maxHeight: .infinity)

            Form {
                Section(L("output.run")) {
                    LabeledContent(L("output.runID"), value: summary.runID)
                    Button(L("output.showRunFolder")) { reveal(summary.runDir) }
                }
                Section(L("output.exports")) {
                    ForEach(summary.exports) { item in
                        HStack {
                            Text(DeliveryName.of(item.format))
                            Spacer()
                            if item.exists {
                                Button(L("output.showInFinder")) { reveal(item.url) }
                            } else {
                                Text(L("output.missingFile")).foregroundStyle(.orange)
                            }
                        }
                        .help(item.url.path)
                    }
                    if summary.exports.contains(where: { $0.format != "flat_2d" }) {
                        Text(L("output.immersiveLater")).font(.caption).foregroundStyle(.secondary)
                    }
                }
                Section(L("output.qa")) {
                    switch summary.report {
                    case .issues(let issues):
                        if issues.isEmpty {
                            Label(L("output.qa.none"), systemImage: "checkmark.circle").foregroundStyle(.green)
                        }
                        ForEach(Array(issues.enumerated()), id: \.offset) { _, issue in QAIssueRow(issue: issue) }
                    case .markdown(let text):
                        TextBlock(text: text)
                    case .unavailable:
                        Text(L("output.qa.unavailable")).foregroundStyle(.secondary)
                    }
                }
                Section(L("output.credits")) {
                    if let credits = summary.creditsText {
                        TextBlock(text: credits)
                    } else {
                        Text(L("output.credits.none")).foregroundStyle(.secondary)
                    }
                }
                if let manifest = summary.manifestText {
                    Section {
                        DisclosureGroup(L("output.manifest")) { TextBlock(text: manifest) }
                    }
                }
                Section(L("output.versions")) {
                    if versions.isEmpty {
                        Text(L("output.versions.none")).foregroundStyle(.secondary)
                    }
                    ForEach(versions, id: \.path) { version in
                        HStack {
                            Text(version.created.map(Format.date) ?? URL(fileURLWithPath: version.path).lastPathComponent)
                            Spacer()
                            Button(L("output.showInFinder")) { reveal(URL(fileURLWithPath: version.path)) }
                        }
                        .help(version.path)
                    }
                }
            }
            .formStyle(.grouped)
            .frame(minWidth: 320, idealWidth: 380, maxWidth: 520)
        }
    }

    private func reveal(_ url: URL) {
        NSWorkspace.shared.activateFileViewerSelecting([url])
    }
}

private struct TextBlock: View {
    let text: String

    var body: some View {
        ScrollView {
            Text(text)
                .font(.caption.monospaced())
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(maxHeight: 200)
    }
}


/// AppKit player. SwiftUI's `VideoPlayer` aborts at runtime in a SwiftPM-built app
/// ("failed to demangle superclass of VideoPlayerView"), so `AVPlayerView` is wrapped directly.
private struct PlayerView: NSViewRepresentable {
    let player: AVPlayer?

    func makeNSView(context: Context) -> AVPlayerView {
        let view = AVPlayerView()
        view.controlsStyle = .inline
        view.player = player
        return view
    }

    func updateNSView(_ view: AVPlayerView, context: Context) {
        if view.player !== player { view.player = player }
    }
}
