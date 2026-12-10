import StudioKit
import SwiftUI

struct ContentView: View {
    @Bindable var model: AppModel

    var body: some View {
        NavigationSplitView {
            ProjectSidebar(model: model)
                .navigationSplitViewColumnWidth(min: 220, ideal: 270, max: 400)
        } detail: {
            DetailView(model: model)
        }
        .alert(item: $model.alert) { alert in
            switch alert {
            case .message(let title, let detail):
                return Alert(title: Text(title), message: Text(detail), dismissButton: .default(Text(L("common.ok"))))
            case .confirmRemove(let id):
                return Alert(title: Text(L("alert.removeUnsaved.title")), message: Text(L("alert.removeUnsaved.message")),
                             primaryButton: .destructive(Text(L("alert.removeUnsaved.remove"))) { model.remove(id) },
                             secondaryButton: .cancel(Text(L("common.cancel"))))
            }
        }
        .overlay {
            if model.isClosingPaidRun { ClosingPaidRunView() }
        }
    }
}

/// Quit with a paid run: covers the window (no control can be reached, nothing to dismiss) while
/// the engine cancels the remote job and settles its cost.
private struct ClosingPaidRunView: View {
    var body: some View {
        ZStack {
            Rectangle().fill(.regularMaterial)
            VStack(spacing: 12) {
                ProgressView()
                Text(L("quit.closing.title")).font(.headline)
                Text(L("quit.closing.detail")).font(.callout).foregroundStyle(.secondary)
                    .multilineTextAlignment(.center).frame(maxWidth: 420)
            }
            .padding(24)
        }
        .contentShape(Rectangle())
        .onTapGesture {}  // swallow clicks
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isModal)
    }
}

struct DetailView: View {
    @Bindable var model: AppModel

    var body: some View {
        VStack(spacing: 0) {
            if model.selection != nil, EngineBanner.isShown(for: model.engine.state) {
                EngineBanner(model: model)
                Divider()
            }
            content
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    @ViewBuilder private var content: some View {
        if let id = model.selection, let project = model.library.project(id) {
            if !project.exists {
                ContentUnavailableView {
                    Label(L("detail.missing.title"), systemImage: "questionmark.folder")
                } description: {
                    Text(L("detail.missing.message \(project.url.path)"))
                } actions: {
                    Button(L("detail.missing.remove")) { model.requestRemove(id) }
                    Button(L("detail.missing.retry")) { model.select(id) }
                }
            } else if let editor = model.editors[id] {
                ProjectDetailView(model: model, project: project, editor: editor)
                    .id(id)
            } else {
                ContentUnavailableView {
                    Label(L("detail.openFailed.title"), systemImage: "exclamationmark.triangle")
                } description: {
                    Text(model.openErrors[id] ?? "")
                } actions: {
                    Button(L("detail.missing.retry")) { model.select(id) }
                }
            }
        } else if model.engine.state == .notFound || isFailed {
            EnginePanel(model: model)
        } else {
            ContentUnavailableView {
                Label(L("detail.noSelection.title"), systemImage: "doc.text")
            } description: {
                Text(L("detail.noSelection.message"))
            } actions: {
                Button(L("toolbar.addBrief")) { model.addBriefs(Panels.chooseBriefs()) }
                Button(L("toolbar.newBrief")) { Panels.newBrief(model: model) }
            }
        }
    }

    private var isFailed: Bool {
        if case .failed = model.engine.state { return true }
        return false
    }
}
