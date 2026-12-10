import AppKit
import Foundation
import IASBridge
import Observation
import StudioKit

/// Composition root of the app state: project list, engine session and open brief editors.
@MainActor
@Observable
final class AppModel {
    enum Alert: Identifiable {
        case message(title: String, detail: String)
        case confirmRemove(UUID)

        var id: String {
            switch self {
            case .message(let title, let detail): return "m:\(title):\(detail)"
            case .confirmRemove(let id): return "r:\(id)"
            }
        }
    }

    /// Sections of a project's detail area.
    enum DetailTab: String, CaseIterable, Identifiable {
        case brief, render, output
        var id: String { rawValue }
    }

    let library: ProjectLibrary
    let engine: EngineSession
    let render: RenderCenter
    var detailTab: DetailTab = .brief
    private(set) var selection: UUID?
    private(set) var editors: [UUID: BriefEditorModel] = [:]
    private(set) var openErrors: [UUID: String] = [:]
    var alert: Alert?

    /// The real app passes the Keychain store, or a file store inside `IAS_SUPPORT_DIR` when that
    /// override is set (`RunPodSecret.store()`).
    init(library: ProjectLibrary = ProjectLibrary(),
         engine: EngineSession = EngineSession(secrets: RunPodSecret.store())) {
        self.library = library
        self.engine = engine
        self.render = RenderCenter(access: .session(engine))
        engine.onReady = { [weak self] service in self?.engineBecameReady(service) }
        render.productionIDOf = { [weak self] id in self?.productionID(of: id) }
    }

    /// The production id of a project: from the open editor's text, else from the file.
    func productionID(of id: UUID) -> String? {
        editors[id]?.fields.productionID ?? library.project(id)?.productionID
    }

    /// What the render screen needs to know about a project's brief.
    func briefReadiness(_ id: UUID) -> BriefReadiness? {
        guard let project = library.project(id) else { return nil }
        let editor = editors[id]
        let validation: BriefReadiness.Validation
        if let result = editor?.validator.lastResult {
            let errors = result.issues.filter { $0.severity == .error }.count
            validation = result.valid && errors == 0 ? .valid : .invalid(errors: max(errors, 1))
        } else {
            switch project.status {
            case .valid: validation = .valid
            case .invalid(let errors, _): validation = .invalid(errors: max(errors, 1))
            case .unknown, .unreadable: validation = .unknown
            }
        }
        // A paid approval is bound to the saved bytes, and cinematic's `approval: approved` is read
        // from them too (never from unsaved text, never written by the app).
        let data = try? Data(contentsOf: project.url)
        return BriefReadiness(url: project.url, productionID: productionID(of: id),
                              hasUnsavedChanges: editor?.isDirty ?? false, validation: validation,
                              deliveries: editor?.fields.deliveries.value ?? [],
                              contentDigest: data.map(BriefFacts.digest(of:)),
                              approvedInBrief: data.map { BriefFacts.isApproved(text: String(decoding: $0, as: UTF8.self)) }
                                  ?? false)
    }

    /// Saves the brief of `id` (used by the render screen's "save first").
    func save(_ id: UUID) {
        guard let editor = editors[id], editor.isDirty else { return }
        do {
            try editor.save(overwrite: false)
            library.refresh(id)
        } catch BriefFileError.changedOnDisk {
            selection = id
            detailTab = .brief  // the editor shows the conflict banner
        } catch {
            alert = .message(title: L("alert.saveFailed.title"), detail: String(describing: error))
        }
    }

    var hasActiveRun: Bool { render.hasActiveRun }
    var hasActivePaidRun: Bool { render.hasActivePaidRun }

    var selectedEditor: BriefEditorModel? { selection.flatMap { editors[$0] } }
    var hasUnsavedChanges: Bool { editors.values.contains { $0.isDirty } }

    func isDirty(_ id: UUID) -> Bool { editors[id]?.isDirty ?? false }

    // MARK: - Selection and editors

    func select(_ id: UUID?) {
        selection = id
        guard let id else { return }
        library.refresh(id)
        openEditorIfNeeded(id)
        editors[id]?.syncWithDisk()
    }

    private func openEditorIfNeeded(_ id: UUID) {
        guard editors[id] == nil, let project = library.project(id), project.exists else { return }
        let engine = self.engine
        let validator = BriefValidator(service: { engine.service })
        validator.onResult = { [weak self] result in self?.library.record(result, for: id) }
        do {
            editors[id] = try BriefEditorModel(fileURL: project.url, validator: validator)
            openErrors[id] = nil
        } catch BriefFileError.notUTF8 {
            openErrors[id] = L("editor.openFailed.notUTF8")
        } catch {
            openErrors[id] = String(describing: error)
        }
    }

    func syncAllWithDisk() {
        library.refresh()
        for editor in editors.values { editor.syncWithDisk() }
    }

    // MARK: - Project list

    func addBriefs(_ urls: [URL]) {
        var last: UUID?
        for url in urls {
            do {
                last = try library.add(url)
            } catch {
                alert = .message(title: L("alert.addFailed.title"), detail: String(describing: error))
            }
        }
        if let last { select(last) }
        validateUnknownProjects()
    }

    func createBrief(at url: URL) {
        let id = BriefTemplate.productionID(fromFileName: url.lastPathComponent)
        let name = url.deletingPathExtension().lastPathComponent
        do {
            try Data(BriefTemplate.text(id: id, name: name).utf8).write(to: url, options: .atomic)
        } catch {
            alert = .message(title: L("alert.createFailed.title"), detail: String(describing: error))
            return
        }
        addBriefs([url])
    }

    func requestRemove(_ id: UUID) {
        if isDirty(id) {
            alert = .confirmRemove(id)
        } else {
            remove(id)
        }
    }

    func remove(_ id: UUID) {
        if render.activeRun?.projectID == id {
            alert = .message(title: L("alert.removeRunning.title"), detail: L("alert.removeRunning.message"))
            return
        }
        render.removeSession(for: id)
        editors[id]?.validator.cancel()
        editors[id] = nil
        openErrors[id] = nil
        if selection == id { selection = nil }
        do {
            try library.remove(id)
        } catch {
            alert = .message(title: L("alert.removeFailed.title"), detail: String(describing: error))
        }
    }

    // MARK: - Saving


    func saveSelected(overwrite: Bool = false) {
        guard let editor = selectedEditor, let id = selection, editor.isDirty || overwrite else { return }
        do {
            try editor.save(overwrite: overwrite)
            library.refresh(id)
        } catch BriefFileError.changedOnDisk {
            // The editor shows the conflict banner (reload or overwrite).
        } catch {
            alert = .message(title: L("alert.saveFailed.title"), detail: String(describing: error))
        }
    }

    func reloadSelected() {
        guard let editor = selectedEditor else { return }
        do {
            try editor.reloadFromDisk()
        } catch {
            alert = .message(title: L("alert.reloadFailed.title"), detail: String(describing: error))
        }
    }

    // MARK: - Engine

    func startEngine() async {
        guard !render.hasActiveRun else { return }  // restarting would cancel the run
        render.hub.detach()
        await engine.start()
        if engine.service == nil {
            // Without an engine every open editor shows "motore non disponibile".
            for editor in editors.values { editor.validator.revalidate() }
        }
    }

    func setEnginePath(_ url: URL?) async {
        guard !render.hasActiveRun else { return }
        render.hub.detach()
        do {
            try await engine.setEnginePath(url)
        } catch {
            alert = .message(title: L("alert.settingsFailed.title"), detail: String(describing: error))
        }
    }

    /// Stores the Blender path (nil = automatic) and restarts the engine so it gets `IAS_BLENDER`.
    func setBlenderPath(_ url: URL?) async {
        guard !render.hasActiveRun else { return }
        render.hub.detach()
        do {
            try await engine.setBlenderPath(url.map(BlenderLocator.executable(forChoice:)))
        } catch {
            alert = .message(title: L("alert.settingsFailed.title"), detail: String(describing: error))
        }
    }

    // MARK: - RunPod settings (each change restarts the engine, never during a run)

    func setRunPodSettings(_ runpod: RunPodSettings) async {
        guard !render.hasActiveRun else { return }
        render.hub.detach()
        do {
            try await engine.setRunPodSettings(runpod)
        } catch {
            alert = .message(title: L("alert.settingsFailed.title"), detail: EngineSession.describe(error))
        }
    }

    func setRunPodKey(_ key: String) async {
        guard !render.hasActiveRun else { return }
        render.hub.detach()
        do {
            try await engine.setRunPodKey(key)
        } catch {
            alert = .message(title: L("alert.keyFailed.title"), detail: EngineSession.describe(error))
        }
    }

    func removeRunPodKey() async {
        guard !render.hasActiveRun else { return }
        render.hub.detach()
        do {
            try await engine.removeRunPodKey()
        } catch {
            alert = .message(title: L("alert.keyFailed.title"), detail: EngineSession.describe(error))
        }
    }

    /// True while a quit waits for the remote cancel of a paid run (non-dismissable closing state).
    private(set) var isClosingPaidRun = false

    /// App quit, first step: cancels the active run. A paid run's `run.finished` is awaited (up to
    /// `RenderCenter.paidQuitTimeout`) while the closing state is shown; the hub stays attached so
    /// the event reaches the session.
    func stopRunForQuit() async -> RenderCenter.QuitStop {
        if render.hasActivePaidRun { isClosingPaidRun = true }
        return await render.stopActiveRunForQuit()
    }

    /// App quit, second step: stops the engine.
    func shutdownEngine() async {
        render.hub.detach()
        await engine.shutdown()
    }

    private func engineBecameReady(_ service: any EngineService) {
        for editor in editors.values { editor.validator.revalidate() }
        validateUnknownProjects()
        if let runs = service as? any RenderService {
            render.engineReady(runs)
        }
    }

    private func validateUnknownProjects() {
        guard let service = engine.service else { return }
        let library = self.library
        Task { await library.validateUnknown(using: service) }
    }
}
