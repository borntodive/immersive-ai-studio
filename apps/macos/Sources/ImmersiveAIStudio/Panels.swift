import AppKit
import UniformTypeIdentifiers

/// Native open/save panels (the app is not sandboxed: plain file URLs are enough).
@MainActor
enum Panels {
    static var yamlTypes: [UTType] {
        var types: [UTType] = [.yaml]
        if let yml = UTType(filenameExtension: "yml"), !types.contains(yml) { types.append(yml) }
        return types
    }

    static func chooseBriefs() -> [URL] {
        let panel = NSOpenPanel()
        panel.title = L("panel.addBrief.title")
        panel.prompt = L("panel.addBrief.prompt")
        panel.allowedContentTypes = yamlTypes
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        return panel.runModal() == .OK ? panel.urls : []
    }

    static func newBrief(model: AppModel) {
        let panel = NSSavePanel()
        panel.title = L("panel.newBrief.title")
        panel.prompt = L("panel.newBrief.prompt")
        panel.nameFieldStringValue = L("panel.newBrief.defaultName") + ".yaml"
        panel.allowedContentTypes = [.yaml]
        panel.canCreateDirectories = true
        guard panel.runModal() == .OK, let url = panel.url else { return }
        model.createBrief(at: url)
    }

    static func chooseBlender() -> URL? {
        let panel = NSOpenPanel()
        panel.title = L("panel.blender.title")
        panel.message = L("panel.blender.message")
        panel.prompt = L("panel.blender.prompt")
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.directoryURL = URL(fileURLWithPath: "/Applications", isDirectory: true)
        return panel.runModal() == .OK ? panel.url : nil
    }

    static func chooseEngine() -> URL? {
        let panel = NSOpenPanel()
        panel.title = L("panel.engine.title")
        panel.message = L("panel.engine.message")
        panel.prompt = L("panel.engine.prompt")
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.treatsFilePackagesAsDirectories = true
        panel.showsHiddenFiles = true
        return panel.runModal() == .OK ? panel.url : nil
    }
}
