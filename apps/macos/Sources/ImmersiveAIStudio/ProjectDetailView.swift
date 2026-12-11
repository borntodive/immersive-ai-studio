import StudioKit
import SwiftUI

/// A project's detail area: Brief, Render and Output, chosen with a segmented control in the toolbar.
struct ProjectDetailView: View {
    @Bindable var model: AppModel
    let project: ProjectSummary
    let editor: BriefEditorModel

    var body: some View {
        Group {
            switch model.detailTab {
            case .brief:
                BriefEditorView(model: model, project: project, editor: editor)
            case .render:
                RenderView(model: model, project: project, session: model.render.session(for: project.id))
            case .output:
                OutputView(model: model, project: project, session: model.render.session(for: project.id))
            }
        }
        .navigationTitle(project.title)
        .toolbar {
            ToolbarItem(placement: .principal) {
                Picker(L("detail.tabs"), selection: $model.detailTab) {
                    Text(L("detail.tab.brief")).tag(AppModel.DetailTab.brief)
                    Text(L("detail.tab.render")).tag(AppModel.DetailTab.render)
                    Text(L("detail.tab.output")).tag(AppModel.DetailTab.output)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize()
            }
        }
    }
}

/// Formatting helpers shared by the render and output screens.
enum Format {
    static func eur(_ value: Double) -> String {
        value.formatted(.currency(code: "EUR").locale(Locale(identifier: "it_IT")))
    }

    /// EUR with up to 4 decimals: paid audio and short renders cost fractions of a cent.
    static func eurPrecise(_ value: Double) -> String {
        value.formatted(.currency(code: "EUR").precision(.fractionLength(2...4)).locale(Locale(identifier: "it_IT")))
    }

    static func duration(_ seconds: TimeInterval) -> String {
        Duration.seconds(max(0, seconds.rounded())).formatted(.units(allowed: [.hours, .minutes, .seconds], width: .abbreviated))
    }

    static func date(_ date: Date) -> String {
        date.formatted(date: .abbreviated, time: .shortened)
    }

    static func number(_ value: Double) -> String {
        value.formatted(.number.precision(.fractionLength(0...2)).locale(Locale(identifier: "it_IT")))
    }
}
