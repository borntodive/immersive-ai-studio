import StudioKit
import SwiftUI

/// Full panel shown when no brief is selected and the engine is missing or failed.
struct EnginePanel: View {
    @Bindable var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            switch model.engine.state {
            case .failed(let detail):
                Label(L("engine.failed.title"), systemImage: "exclamationmark.triangle.fill")
                    .font(.title2.bold())
                    .foregroundStyle(.primary)
                Text(L("engine.failed.message"))
                ScrollView {
                    Text(detail)
                        .font(.system(.callout, design: .monospaced))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 160)
                .padding(8)
                .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 6))
            default:
                Label(L("engine.notFound.title"), systemImage: "shippingbox")
                    .font(.title2.bold())
                Text(L("engine.notFound.message"))
                VStack(alignment: .leading, spacing: 4) {
                    Text(L("engine.notFound.order1"))
                    Text(L("engine.notFound.order2"))
                    Text(L("engine.notFound.order3"))
                    Text(L("engine.notFound.order4"))
                }
                .padding(.leading, 8)
                Text(L("engine.notFound.install"))
                    .textSelection(.enabled)
            }
            Text(L("engine.editorStillWorks"))
                .foregroundStyle(.secondary)
            HStack {
                Button(L("engine.chooseExecutable")) {
                    if let url = Panels.chooseEngine() { Task { await model.setEnginePath(url) } }
                }
                .buttonStyle(.borderedProminent)
                Button(L("engine.retry")) { Task { await model.startEngine() } }
            }
        }
        .frame(maxWidth: 560, alignment: .leading)
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// Compact strip above the editor while the engine is missing or failed.
struct EngineBanner: View {
    @Bindable var model: AppModel

    static func isShown(for state: EngineSession.State) -> Bool {
        switch state {
        case .notFound, .failed: return true
        default: return false
        }
    }

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(.orange)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).bold()
                Text(L("engine.banner.message"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button(L("engine.chooseExecutable")) {
                if let url = Panels.chooseEngine() { Task { await model.setEnginePath(url) } }
            }
            Button(L("engine.retry")) { Task { await model.startEngine() } }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(.bar)
        .help(detail)
    }

    private var title: String {
        if case .failed = model.engine.state { return L("engine.failed.title") }
        return L("engine.notFound.title")
    }

    private var detail: String {
        if case .failed(let message) = model.engine.state { return message }
        return L("engine.notFound.message")
    }
}

struct SettingsView: View {
    @Bindable var model: AppModel

    var body: some View {
        Form {
            Section(L("settings.engine.section")) {
                LabeledContent(L("settings.engine.configured")) {
                    Text(model.engine.settings.enginePath ?? L("settings.engine.automatic"))
                        .textSelection(.enabled)
                        .lineLimit(2)
                        .truncationMode(.middle)
                }
                LabeledContent(L("settings.engine.inUse")) {
                    Text(model.engine.command?.executable.path ?? L("settings.engine.none"))
                        .textSelection(.enabled)
                        .lineLimit(2)
                        .truncationMode(.middle)
                }
                LabeledContent(L("settings.engine.version")) {
                    Text(versionText)
                }
                HStack {
                    Button(L("engine.chooseExecutable")) {
                        if let url = Panels.chooseEngine() { Task { await model.setEnginePath(url) } }
                    }
                    Button(L("settings.engine.useAutomatic")) { Task { await model.setEnginePath(nil) } }
                        .disabled(model.engine.settings.enginePath == nil)
                    Spacer()
                    Button(L("engine.retry")) { Task { await model.startEngine() } }
                }
                .disabled(model.hasActiveRun)
            }
            Section(L("settings.tools.section")) {
                LabeledContent(L("settings.blender.configured")) {
                    Text(model.engine.settings.blenderPath ?? L("settings.engine.automatic"))
                        .textSelection(.enabled)
                        .lineLimit(2)
                        .truncationMode(.middle)
                }
                LabeledContent(L("settings.blender.inUse")) {
                    ToolStatus(url: model.engine.blender ?? model.engine.tools.blender,
                               missing: L("settings.blender.missing"))
                }
                HStack {
                    Button(L("settings.blender.choose")) {
                        if let url = Panels.chooseBlender() { Task { await model.setBlenderPath(url) } }
                    }
                    Button(L("settings.engine.useAutomatic")) { Task { await model.setBlenderPath(nil) } }
                        .disabled(model.engine.settings.blenderPath == nil)
                }
                .disabled(model.hasActiveRun)
                LabeledContent(L("settings.ffmpeg")) {
                    ToolStatus(url: model.engine.tools.ffmpeg, missing: L("settings.ffmpeg.missing"))
                }
                LabeledContent(L("settings.ffprobe")) {
                    ToolStatus(url: model.engine.tools.ffprobe, missing: L("settings.ffmpeg.missing"))
                }
                if model.hasActiveRun {
                    Text(L("settings.runActive")).font(.caption).foregroundStyle(.secondary)
                }
            }
            RunPodSettingsSection(model: model)
        }
        .formStyle(.grouped)
        .frame(width: 600)
        .frame(minHeight: 640)
    }

    private struct ToolStatus: View {
        let url: URL?
        let missing: String

        var body: some View {
            if let url {
                Label(url.path, systemImage: "checkmark.circle.fill")
                    .labelStyle(.titleAndIcon)
                    .foregroundStyle(.primary)
                    .lineLimit(2)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
            } else {
                Label(missing, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange)
            }
        }
    }

    private var versionText: String {
        switch model.engine.state {
        case .ready(let engine, let proto): return L("settings.engine.versionValue \(engine) \(proto)")
        case .starting, .idle: return L("engine.starting")
        case .notFound: return L("engine.notFound.short")
        case .failed: return L("engine.failed.short")
        }
    }
}
