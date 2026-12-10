import IASBridge
import StudioKit
import SwiftUI

/// Editor brief: form and YAML side by side (both views of the same `BriefDocument`), issue list and status.
struct BriefEditorView: View {
    @Bindable var model: AppModel
    let project: ProjectSummary
    @Bindable var editor: BriefEditorModel
    @State private var caret: CaretRequest?

    var body: some View {
        VStack(spacing: 0) {
            if editor.hasDiskConflict {
                DiskConflictBanner(model: model)
                Divider()
            }
            HSplitView {
                BriefFormView(editor: editor, availablePlugins: model.engine.plugins,
                              engineReady: model.engine.service != nil)
                    .frame(minWidth: 320, idealWidth: 380, maxWidth: 520, maxHeight: .infinity)
                VSplitView {
                    YAMLTextView(text: $editor.text, caret: caret)
                        .frame(minHeight: 220)
                    VStack(spacing: 0) {
                        IssueList(validator: editor.validator) { issue in
                            guard let line = issue.line else { return }
                            caret = CaretRequest(utf16Offset: TextPosition.utf16Offset(in: editor.text, line: line,
                                                                                       column: issue.column))
                        }
                        Divider()
                        StatusLine(validator: editor.validator, isDirty: editor.isDirty)
                    }
                    .frame(minHeight: 110, idealHeight: 170)
                }
                .frame(minWidth: 420, maxHeight: .infinity)
            }
            // Fill the detail area even when the form shows a compact placeholder (invalid YAML).
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .navigationTitle(project.title)
        .navigationSubtitle(editor.isDirty ? L("editor.subtitle.unsaved \(project.url.lastPathComponent)")
                                           : project.url.lastPathComponent)
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button { model.saveSelected() } label: {
                    Label(L("toolbar.save"), systemImage: "square.and.arrow.down")
                }
                .help(L("toolbar.save.help"))
                .disabled(!editor.isDirty)
            }
        }
    }
}

struct DiskConflictBanner: View {
    @Bindable var model: AppModel

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "exclamationmark.arrow.triangle.2.circlepath")
                .foregroundStyle(.orange)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(L("conflict.title")).bold()
                Text(L("conflict.message")).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            Button(L("conflict.reload")) { model.reloadSelected() }
            Button(L("conflict.overwrite")) { model.saveSelected(overwrite: true) }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(.bar)
    }
}

struct IssueList: View {
    let validator: BriefValidator
    let onSelect: (BriefIssue) -> Void

    var body: some View {
        let issues = validator.lastResult?.issues ?? []
        List {
            ForEach(Array(issues.enumerated()), id: \.offset) { _, issue in
                Button { onSelect(issue) } label: {
                    IssueRow(issue: issue)
                }
                .buttonStyle(.plain)
                .disabled(issue.line == nil)
            }
        }
        .listStyle(.inset)
        .overlay {
            if issues.isEmpty {
                Text(validator.lastResult == nil ? L("issues.none.yet") : L("issues.none"))
                    .foregroundStyle(.secondary)
            }
        }
    }
}

struct IssueRow: View {
    let issue: BriefIssue

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: icon)
                .foregroundStyle(color)
                .accessibilityLabel(severityLabel)
            Text(issue.message)
                .frame(maxWidth: .infinity, alignment: .leading)
                .textSelection(.enabled)
            if let line = issue.line {
                Text(L("issues.line \(line)"))
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
        }
        .contentShape(Rectangle())
        .help(issue.path.isEmpty ? issue.code : "\(issue.code) · \(issue.path)")
    }

    private var icon: String {
        switch issue.severity {
        case .error: return "xmark.octagon.fill"
        case .warning: return "exclamationmark.triangle.fill"
        case .info: return "info.circle.fill"
        }
    }

    private var color: Color {
        switch issue.severity {
        case .error: return .red
        case .warning: return .yellow
        case .info: return .blue
        }
    }

    private var severityLabel: String {
        switch issue.severity {
        case .error: return L("issues.severity.error")
        case .warning: return L("issues.severity.warning")
        case .info: return L("issues.severity.info")
        }
    }
}

struct StatusLine: View {
    let validator: BriefValidator
    let isDirty: Bool

    var body: some View {
        HStack(spacing: 6) {
            switch validator.state {
            case .idle:
                EmptyView()
            case .validating:
                ProgressView().controlSize(.small)
                Text(L("status.validating"))
            case .result(let r):
                let errors = r.issues.filter { $0.severity == .error }.count
                let warnings = r.issues.filter { $0.severity == .warning }.count
                if r.valid && errors == 0 {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityHidden(true)
                    Text(warnings == 0 ? L("status.valid") : L("status.valid") + " · " + L("status.warnings \(warnings)"))
                } else {
                    Image(systemName: "xmark.octagon.fill").foregroundStyle(.red).accessibilityHidden(true)
                    Text(L("status.errors \(errors)") + (warnings > 0 ? " · " + L("status.warnings \(warnings)") : ""))
                }
            case .engineUnavailable(let message):
                Image(systemName: "bolt.horizontal.circle").foregroundStyle(.orange).accessibilityHidden(true)
                Text(message == nil ? L("status.engineUnavailable") : L("status.validationFailed"))
                    .help(message ?? "")
            }
            Spacer()
            if isDirty {
                Text(L("editor.unsaved"))
                    .foregroundStyle(.secondary)
            }
        }
        .font(.callout)
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
    }
}
