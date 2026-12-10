import AppKit
import SwiftUI

@main
enum StudioMain {
    static func main() {
        if CommandLine.arguments.contains("--self-check-localization") {
            exit(LocalizationSelfCheck.run())
        }
        StudioApp.main()
    }
}

struct StudioApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    var body: some Scene {
        WindowGroup(L("app.title")) {
            ContentView(model: delegate.model)
        }
        .defaultSize(width: 1240, height: 780)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button(L("menu.newBrief")) { Panels.newBrief(model: delegate.model) }
                    .keyboardShortcut("n")
                Button(L("menu.addBrief")) { delegate.model.addBriefs(Panels.chooseBriefs()) }
                    .keyboardShortcut("o")
            }
            CommandGroup(replacing: .saveItem) {
                Button(L("menu.save")) { delegate.model.saveSelected() }
                    .keyboardShortcut("s")
            }
        }

        Settings {
            SettingsView(model: delegate.model)
        }
    }
}

/// Makes the SwiftPM executable a regular app (Dock icon, menu bar, focusable window) and shuts the
/// engine down on quit.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    let model = AppModel()
    private var terminating = false

    func applicationWillFinishLaunching(_ notification: Notification) {
        // Launched with `swift run` there is no bundle: without this the window would not get focus.
        NSApp.setActivationPolicy(.regular)
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.activate()
        Task { await model.startEngine() }
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        model.syncAllWithDisk()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if terminating { return .terminateLater }
        if model.hasUnsavedChanges {
            let alert = NSAlert()
            alert.messageText = L("quit.unsaved.title")
            alert.informativeText = L("quit.unsaved.message")
            alert.addButton(withTitle: L("quit.unsaved.cancel"))
            alert.addButton(withTitle: L("quit.unsaved.quit"))
            if alert.runModal() != .alertSecondButtonReturn { return .terminateCancel }
        }
        if model.hasActiveRun {
            let alert = NSAlert()
            alert.messageText = L("quit.running.title")
            alert.informativeText = model.hasActivePaidRun ? L("quit.running.paidMessage") : L("quit.running.message")
            alert.addButton(withTitle: L("quit.running.keep"))
            alert.addButton(withTitle: L("quit.running.quit"))
            if alert.runModal() != .alertSecondButtonReturn { return .terminateCancel }
        }
        terminating = true
        var replied = false
        let reply = {
            guard !replied else { return }
            replied = true
            NSApp.reply(toApplicationShouldTerminate: true)
        }
        Task {
            await model.shutdown()
            reply()
        }
        // Never hang the quit on a stuck child (the server also cancels its runs when its stdin closes).
        Task {
            try? await Task.sleep(for: .seconds(10))
            reply()
        }
        return .terminateLater
    }
}
