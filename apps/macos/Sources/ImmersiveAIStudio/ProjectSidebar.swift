import AppKit
import StudioKit
import SwiftUI

struct ProjectSidebar: View {
    @Bindable var model: AppModel

    var body: some View {
        List(selection: Binding(get: { model.selection }, set: { model.select($0) })) {
            Section(L("sidebar.section.projects")) {
                ForEach(model.library.projects) { project in
                    ProjectRow(project: project, isDirty: model.isDirty(project.id))
                        .tag(project.id)
                        .contextMenu {
                            Button(L("sidebar.revealInFinder")) {
                                NSWorkspace.shared.activateFileViewerSelecting([project.url])
                            }
                            .disabled(!project.exists)
                            Divider()
                            Button(L("sidebar.remove")) { model.requestRemove(project.id) }
                        }
                }
            }
        }
        .overlay {
            if model.library.projects.isEmpty {
                ContentUnavailableView(L("sidebar.empty.title"), systemImage: "doc.badge.plus",
                                       description: Text(L("sidebar.empty.message")))
            }
        }
        .safeAreaInset(edge: .bottom) {
            EngineFooter(model: model)
        }
        .toolbar {
            ToolbarItemGroup {
                Button { model.addBriefs(Panels.chooseBriefs()) } label: {
                    Label(L("toolbar.addBrief"), systemImage: "plus")
                }
                .help(L("toolbar.addBrief"))
                Button { Panels.newBrief(model: model) } label: {
                    Label(L("toolbar.newBrief"), systemImage: "doc.badge.plus")
                }
                .help(L("toolbar.newBrief"))
                Button { if let id = model.selection { model.requestRemove(id) } } label: {
                    Label(L("toolbar.remove"), systemImage: "minus")
                }
                .help(L("toolbar.remove.help"))
                .disabled(model.selection == nil)
            }
        }
    }
}

struct ProjectRow: View {
    let project: ProjectSummary
    let isDirty: Bool

    var body: some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 4) {
                    Text(project.title)
                        .lineLimit(1)
                    if isDirty {
                        Image(systemName: "circle.fill")
                            .font(.system(size: 6))
                            .foregroundStyle(.secondary)
                            .accessibilityLabel(L("project.unsaved"))
                            .help(L("project.unsaved"))
                    }
                }
                Text(project.productionID ?? project.url.lastPathComponent)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Spacer(minLength: 4)
            ValidationBadge(exists: project.exists, status: project.status)
        }
        .help(project.url.path)
    }
}

struct ValidationBadge: View {
    let exists: Bool
    let status: ProjectValidationStatus

    var body: some View {
        Group {
            if !exists {
                Image(systemName: "questionmark.folder")
                    .foregroundStyle(.orange)
                    .badgeLabel(L("project.status.missing"))
            } else {
                switch status {
                case .unknown:
                    Image(systemName: "circle.dashed")
                        .foregroundStyle(.secondary)
                        .badgeLabel(L("project.status.unknown"))
                case .unreadable:
                    Image(systemName: "doc.questionmark")
                        .foregroundStyle(.orange)
                        .badgeLabel(L("project.status.unreadable"))
                case .valid(let warnings):
                    HStack(spacing: 2) {
                        Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                        if warnings > 0 {
                            Text(verbatim: "\(warnings)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                        }
                    }
                    .badgeLabel(warnings > 0 ? L("project.status.validWithWarnings \(warnings)") : L("status.valid"))
                case .invalid(let errors, let warnings):
                    HStack(spacing: 2) {
                        Image(systemName: "xmark.octagon.fill").foregroundStyle(.red)
                        Text(verbatim: "\(errors)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    }
                    .badgeLabel(L("status.errors \(errors)") + ", " + L("status.warnings \(warnings)"))
                }
            }
        }
        .imageScale(.medium)
    }
}

private extension View {
    func badgeLabel(_ text: String) -> some View {
        accessibilityElement(children: .ignore)
            .accessibilityLabel(text)
            .help(text)
    }
}

/// Engine status at the bottom of the sidebar.
struct EngineFooter: View {
    @Bindable var model: AppModel

    var body: some View {
        VStack(spacing: 0) {
            Divider()
            HStack(spacing: 6) {
                switch model.engine.state {
                case .idle, .starting:
                    ProgressView().controlSize(.small)
                    Text(L("engine.starting"))
                case .ready(let engine, let proto):
                    Image(systemName: "circle.fill").foregroundStyle(.green).font(.system(size: 8))
                        .accessibilityHidden(true)
                    Text(L("engine.ready \(engine) \(proto)"))
                case .notFound:
                    Image(systemName: "circle.fill").foregroundStyle(.orange).font(.system(size: 8))
                        .accessibilityHidden(true)
                    Text(L("engine.notFound.short"))
                case .failed:
                    Image(systemName: "circle.fill").foregroundStyle(.red).font(.system(size: 8))
                        .accessibilityHidden(true)
                    Text(L("engine.failed.short"))
                }
                Spacer()
            }
            .font(.caption)
            .foregroundStyle(.secondary)
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
        }
    }
}
