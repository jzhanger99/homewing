// Homewing for Mac: press Control + Space anywhere, then talk or type.
// The work is done by the Python engine (src/homewing/app.py), which this app starts and talks to in lines of JSON.

import AVFoundation
import AppKit
import Carbon.HIToolbox
import ServiceManagement
import SwiftUI

let appVersion = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0"

// MARK: - The engine

/// Installs the engine on first run, starts it, and passes messages.
final class Engine {
    var hear: ([String: Any]) -> Void = { _ in }
    private var process: Process?
    private var input: FileHandle?
    private var rest = Data()
    private let home = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Homewing")
    private var folder: URL { home.appendingPathComponent("engine-\(appVersion)") }
    private var program: URL { folder.appendingPathComponent("bin/homewing") }
    private var ready: URL { folder.appendingPathComponent("ready") }

    /// Which engine this app carries. A rebuilt app with the same version number still brings its own.
    private let build = Bundle.main.object(forInfoDictionaryKey: "HomewingEngine") as? String ?? appVersion

    var installed: Bool { (try? String(contentsOf: ready, encoding: .utf8)) == build }
    var installedBefore: Bool { ((try? FileManager.default.contentsOfDirectory(atPath: home.path)) ?? []).contains { $0.hasPrefix("engine-") } }

    /// Puts Python and Homewing in a folder of their own. Nothing else on the Mac is touched.
    func install() throws {
        let files = FileManager.default
        try files.createDirectory(at: home, withIntermediateDirectories: true)
        for old in (try? files.contentsOfDirectory(at: home, includingPropertiesForKeys: nil)) ?? [] where old.lastPathComponent.hasPrefix("engine-") {
            try? files.removeItem(at: old)
        }
        let resources = Bundle.main.resourceURL!
        let wheel = try files.contentsOfDirectory(at: resources, includingPropertiesForKeys: nil).first { $0.pathExtension == "whl" }!
        try run(["venv", "--quiet", "--python", "3.12", "--python-preference", "only-managed", folder.path])
        try run(["pip", "install", "--quiet", "--python", folder.appendingPathComponent("bin/python").path, "homewing[voice,local-stt] @ \(wheel.absoluteURL.absoluteString)"])
        try build.write(to: ready, atomically: true, encoding: .utf8)
    }

    private func run(_ arguments: [String]) throws {
        let p = Process(), errors = Pipe()
        p.executableURL = Bundle.main.resourceURL!.appendingPathComponent("uv")
        p.arguments = arguments
        p.environment = ProcessInfo.processInfo.environment.merging([
            "UV_PYTHON_INSTALL_DIR": home.appendingPathComponent("python").path, "UV_NO_CONFIG": "1",
        ]) { $1 }
        p.standardError = errors
        try p.run()
        let said = errors.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        if p.terminationStatus != 0 {
            let text = String(decoding: said, as: UTF8.self).split(separator: "\n").last.map(String.init) ?? ""
            throw NSError(domain: "Homewing", code: 1, userInfo: [NSLocalizedDescriptionKey: "Homewing could not be set up. Check your internet connection and try again. \(text)"])
        }
    }

    func start() {
        guard process == nil else { return }
        let p = Process(), to = Pipe(), from = Pipe()
        p.executableURL = program
        p.arguments = ["app"]
        p.standardInput = to
        p.standardOutput = from
        p.standardError = FileHandle.nullDevice
        from.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            DispatchQueue.main.async { data.isEmpty ? (handle.readabilityHandler = nil) : self?.take(data) }
        }
        p.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async {
                self?.process = nil
                self?.input = nil
                self?.hear(["on": "ended"])
            }
        }
        do { try p.run() } catch { return hear(["on": "error", "text": error.localizedDescription]) }
        process = p
        input = to.fileHandleForWriting
        say(["do": "hello"])
    }

    private func take(_ data: Data) {
        rest.append(data)
        while let end = rest.firstIndex(of: 10) {
            let line = rest[rest.startIndex..<end]
            rest = Data(rest[rest.index(after: end)...])
            if let said = try? JSONSerialization.jsonObject(with: line) as? [String: Any] { hear(said) }
        }
    }

    func say(_ message: [String: Any]) {
        if process == nil { start() }
        guard let data = try? JSONSerialization.data(withJSONObject: message) else { return }
        try? input?.write(contentsOf: data + [10])
    }

    /// The engine ends by itself when its input closes, after closing its browser.
    func stop() {
        guard let p = process else { return }
        p.terminationHandler = nil
        try? input?.close()
        let limit = Date().addingTimeInterval(4)
        while p.isRunning && Date() < limit { usleep(50000) }
        if p.isRunning { p.terminate() }
    }
}

// MARK: - What is going on

final class Model: ObservableObject {
    enum Phase { case resting, listening, working, asking, answered }
    @Published var phase = Phase.resting
    @Published var typed = ""
    @Published var heard = ""
    @Published var steps: [String] = []
    @Published var answer = ""
    @Published var good = true
    @Published var question = (what: "", why: "")
    @Published var level = 0.0
    @Published var progress: (what: String, part: Double?)?
    @Published var trouble = ""
    @Published var missing: [String]? = nil
    @Published var settings: [String: Bool] = [:]
    @Published var micOff = false
    @Published var shortcut = "Control + Space"
    @Published var clash = ""
    var choose: (Shortcut) -> Void = { _ in }
    let engine = Engine()
    var changed: () -> Void = {}

    var isReady: Bool { engine.installed && missing == [] && settings["browser"] == true }
    var busy: Bool { phase == .listening || phase == .working || phase == .asking }

    init() { engine.hear = { [weak self] in self?.hear($0) } }

    func hear(_ m: [String: Any]) {
        let text = m["text"] as? String ?? ""
        switch m["on"] as? String {
        case "state":
            missing = m["missing"] as? [String] ?? []
            settings = m.compactMapValues { $0 as? Bool }
            if missing == [] { progress = nil }
        case "progress": progress = (m["what"] as? String ?? "", m["part"] as? Double)
        case "listening": phase = .listening
        case "level": level = m["v"] as? Double ?? 0
        case "heard":
            heard = text
            if text.isEmpty { phase = .resting; trouble = "I did not hear anything. Press \(shortcut) to try again, or type." } else { phase = .working }
        case "step":
            phase = .working
            steps = Array((steps + [text]).suffix(4))
        case "confirm":
            let what = m["what"] as? String ?? ""
            question = (what.prefix(1).uppercased() + what.dropFirst(), m["why"] as? String ?? "")
            phase = .asking
        case "answer":
            answer = text
            good = m["ok"] as? Bool ?? true
            phase = .answered
        case "error":
            trouble = text
            progress = nil
            phase = .resting
        case "idle": if busy { phase = .resting }
        case "ended":
            progress = nil
            if busy { phase = .resting; trouble = "Homewing stopped unexpectedly. Please try again." }
        default: break
        }
        changed()
    }

    private func clear() { heard = ""; steps = []; answer = ""; trouble = ""; level = 0 }

    func listen() {
        guard !busy else { return }
        clear()
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            micOff = false
            phase = .listening
            engine.say(["do": "listen"])
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .audio) { yes in DispatchQueue.main.async { yes ? self.listen() : (self.micOff = true) } }
        default: micOff = true
        }
        changed()
    }

    func send() {
        let text = typed.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, phase != .working, phase != .asking else { return }
        let wasListening = phase == .listening
        clear()
        typed = ""
        heard = text
        phase = .working
        if wasListening { engine.say(["do": "stop"]) }
        // The engine does one thing at a time, so give it a moment to put the microphone down.
        DispatchQueue.main.asyncAfter(deadline: .now() + (wasListening ? 0.4 : 0)) { self.engine.say(["do": "ask", "text": text]) }
        changed()
    }

    func answer(_ yes: Bool) {
        phase = .working
        engine.say(["do": "answer", "yes": yes])
        changed()
    }

    func stop() { engine.say(["do": "stop"]) }
    func set(_ key: String, _ on: Bool) { engine.say(["do": "set", "key": key, "value": on]) }

    func prepare() {
        trouble = ""
        progress = ("Setting up Homewing", nil)
        DispatchQueue.global().async {
            do {
                if !self.engine.installed { try self.engine.install() }
                DispatchQueue.main.async {
                    self.engine.start()
                    self.set("browser", true)  // the button says so
                    self.engine.say(["do": "prepare"])
                    AVCaptureDevice.requestAccess(for: .audio) { _ in }
                }
            } catch {
                DispatchQueue.main.async { self.hear(["on": "error", "text": error.localizedDescription]) }
            }
        }
    }
}

func openMicrophoneSettings() {
    NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone")!)
}

// MARK: - The shortcut

struct Shortcut: Identifiable, Hashable {
    let id: String, flags: Int
    static let all = [Shortcut(id: "Control + Space", flags: controlKey), Shortcut(id: "Control + Shift + Space", flags: controlKey | shiftKey),
                      Shortcut(id: "Option + Space", flags: optionKey), Shortcut(id: "Control + Option + Space", flags: controlKey | optionKey)]
    /// Apps known to use one of these. macOS does not say when two apps want the same shortcut: only one of them hears it.
    static let others = ["Control + Space": ["Skydive", "Freefall"], "Option + Space": ["ChatGPT", "Claude"]]

    var rival: String? {
        let names = Shortcut.others[id] ?? []
        return NSWorkspace.shared.runningApplications.first { $0.activationPolicy != .prohibited && names.contains($0.localizedName ?? "") }?.localizedName
    }

    /// macOS itself can use Control + Space, to switch between keyboards.
    var switchesKeyboards: Bool {
        guard id == "Control + Space" else { return false }
        let filter = [kTISPropertyInputSourceCategory: kTISCategoryKeyboardInputSource!, kTISPropertyInputSourceIsSelectCapable: true] as CFDictionary
        let keyboards = (TISCreateInputSourceList(filter, false)?.takeRetainedValue() as? [TISInputSource])?.count ?? 1
        let system = CFPreferencesCopyAppValue("AppleSymbolicHotKeys" as CFString, "com.apple.symbolichotkeys" as CFString) as? [String: Any]
        return keyboards > 1 && ((system?["60"] as? [String: Any])?["enabled"] as? Bool ?? true)
    }
}

// MARK: - The panel

struct PanelView: View {
    @ObservedObject var model: Model
    var floating = true
    @FocusState private var typing: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                Button { model.phase == .listening ? model.stop() : model.listen() } label: {
                    Image(systemName: model.phase == .listening ? "waveform" : "mic.fill")
                        .font(.system(size: 17, weight: .semibold))
                        .frame(width: 38, height: 38)
                        .foregroundStyle(model.phase == .listening ? .white : .primary)
                        .background(Circle().fill(model.phase == .listening ? AnyShapeStyle(Color.accentColor) : AnyShapeStyle(.quaternary)))
                        .scaleEffect(model.phase == .listening ? 1 + 0.18 * model.level : 1)
                        .animation(.easeOut(duration: 0.1), value: model.level)
                }
                .buttonStyle(.plain)
                .disabled(model.phase == .working || model.phase == .asking)
                .accessibilityLabel(model.phase == .listening ? "Stop listening" : "Talk")
                TextField(model.phase == .listening ? "Listening… or type here" : model.phase == .working ? "Working on it…" : model.phase == .asking ? "Waiting for you" : "What should I do?", text: $model.typed)
                    .textFieldStyle(.plain)
                    .font(.system(size: 20))
                    .focused($typing)
                    .onSubmit(model.send)
                    .disabled(model.phase == .working || model.phase == .asking)
                if model.phase == .working || model.phase == .asking {
                    ProgressView().controlSize(.small)
                    Button("Stop", action: model.stop).keyboardShortcut(.cancelAction)
                }
            }
            if !model.heard.isEmpty { Text("“\(model.heard)”").font(.title3).textSelection(.enabled) }
            if model.phase == .working {
                ForEach(Array(model.steps.enumerated()), id: \.offset) { i, step in
                    Label(step, systemImage: i == model.steps.count - 1 ? "arrow.right" : "checkmark")
                        .foregroundStyle(i == model.steps.count - 1 ? .primary : .secondary)
                        .lineLimit(1)
                }
            }
            if model.phase == .asking {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Is this OK?").font(.headline)
                    ScrollView { Text(model.question.what).frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled) }.frame(maxHeight: 130).fixedSize(horizontal: false, vertical: true)
                    Text("Homewing asks because \(model.question.why).").font(.callout).foregroundStyle(.secondary)
                    HStack {
                        // No key presses this by accident: approving takes a click.
                        Button("Allow once") { model.answer(true) }
                        Button("Don’t allow") { model.answer(false) }.buttonStyle(.borderedProminent)
                    }
                }
            }
            if model.phase == .answered {
                ScrollView { Text(model.answer).font(.title3).frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled) }.frame(maxHeight: 220).fixedSize(horizontal: false, vertical: true)
            }
            if model.micOff {
                HStack {
                    Text("The microphone is off for Homewing. You can still type.").foregroundStyle(.secondary)
                    Button("Turn it on…", action: openMicrophoneSettings)
                }
            }
            if !model.trouble.isEmpty { Text(model.trouble).foregroundStyle(.secondary).textSelection(.enabled) }
        }
        .padding(18)
        .frame(width: floating ? 620 : 520, alignment: .leading)
        .fixedSize(horizontal: false, vertical: true)
        .background(floating ? AnyShapeStyle(.regularMaterial) : AnyShapeStyle(.quaternary.opacity(0.5)), in: RoundedRectangle(cornerRadius: 20))
        .overlay(RoundedRectangle(cornerRadius: 20).strokeBorder(.separator))
        .onAppear { typing = true }
        .onChange(of: model.phase) { typing = true }
        .onChange(of: model.typed) { if model.phase == .listening && !model.typed.isEmpty { model.stop() } }
    }
}

final class Panel: NSPanel {
    override var canBecomeKey: Bool { true }
    var escape: () -> Void = {}
    override func cancelOperation(_: Any?) { escape() }
}

// MARK: - The window

struct MainView: View {
    @ObservedObject var model: Model
    @State private var settings = false
    private let examples = ["How high is Mount Everest, according to Wikipedia?", "Open YouTube and search for jazz", "Find museums in Denver on Google Maps"]

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            HStack(spacing: 14) {
                Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 56, height: 56)
                VStack(alignment: .leading) {
                    Text(model.isReady ? "Homewing" : "Welcome to Homewing").font(.title.bold())
                    Text(model.isReady ? "Type below, or press the microphone and talk." : "Ask for something, and it uses a web browser for you.").foregroundStyle(.secondary)
                }
            }
            if model.isReady { home } else if let p = model.progress { working(p) } else { start }
            if !model.trouble.isEmpty && !model.isReady { Text(model.trouble).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true) }
        }
        .padding(28)
        .frame(width: 576)
        .fixedSize()
    }

    @ViewBuilder private var home: some View {
        PanelView(model: model, floating: false)
        if model.phase == .resting && model.heard.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                Text("Try one of these").font(.headline)
                ForEach(examples, id: \.self) { text in
                    Button { model.typed = text; model.send() } label: { Label(text, systemImage: "arrow.up.right") }.buttonStyle(.link)
                }
            }
        }
        Divider()
        HStack {
            Image(systemName: "keyboard").foregroundStyle(.secondary)
            Text("From any app:")
            Picker("Shortcut", selection: Binding(get: { model.shortcut }, set: { name in Shortcut.all.first { $0.id == name }.map(model.choose) })) {
                ForEach(Shortcut.all) { Text($0.id).tag($0.id) }
            }.labelsHidden().fixedSize()
            Spacer()
            Button(settings ? "Hide settings" : "Settings") { settings.toggle() }
        }
        if !model.clash.isEmpty { Label(model.clash, systemImage: "exclamationmark.triangle").foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }
        if settings {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(switches, id: \.0) { key, title in
                    Toggle(title, isOn: Binding(get: { model.settings[key] ?? false }, set: { model.set(key, $0) }))
                }
                Toggle("Open Homewing when I log in", isOn: Binding(
                    get: { SMAppService.mainApp.status == .enabled },
                    set: { on in try? on ? SMAppService.mainApp.register() : SMAppService.mainApp.unregister(); model.objectWillChange.send() }))
            }
        }
    }

    private func line(_ icon: String, _ title: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: icon).frame(width: 24).foregroundStyle(Color.accentColor).font(.title3)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.headline)
                Text(text).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    @ViewBuilder private var start: some View {
        line("lock.fill", "Private", "The AI runs on this Mac. Your voice and requests are not sent to an AI company, and there is nothing to pay.")
        line("macwindow", "Its own browser", "It opens, reads, clicks and types there. It does not use your normal browser or its sign-ins. It asks before steps that look hard to undo.")
        if model.engine.installedBefore { line("arrow.down.circle.fill", "An update to finish", "Up to 300 MB. What you already have is kept.") }
        else { line("arrow.down.circle.fill", "One download", "About 5 GB the first time, for the AI, its browser and the parts that run it.") }
        Button { model.prepare() } label: { Text("Allow and set up").frame(maxWidth: .infinity) }
            .buttonStyle(.borderedProminent).controlSize(.large).keyboardShortcut(.defaultAction)
    }

    @ViewBuilder private func working(_ p: (what: String, part: Double?)) -> some View {
        if let part = p.part { ProgressView(value: part) { Text(p.what) } currentValueLabel: { Text("\(Int(part * 100))%") } } else { ProgressView(value: nil as Double?) { Text(p.what) } }
        Text("You can keep using your Mac. If you close this window, setup goes on.").foregroundStyle(.secondary)
    }
}

let switches = [("browser", "May use its browser window"), ("speak", "Say answers aloud"), ("remember_tasks", "Remember finished tasks, to repeat them faster"),
                ("save_training_data", "Save examples on this Mac, to train a model")]

// MARK: - The app

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let model = Model()
    private var panel: Panel!
    private var window: NSWindow?
    private var item: NSStatusItem!
    private var hotKey: EventHotKeyRef?

    func applicationDidFinishLaunching(_: Notification) {
        let same = NSRunningApplication.runningApplications(withBundleIdentifier: Bundle.main.bundleIdentifier ?? "")
        if same.contains(where: { $0 != .current }) { return NSApp.terminate(nil) }
        mainMenu()
        model.choose = { [weak self] in self?.use($0, chosen: true) }
        listenForKeys()
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.button?.image = NSImage(systemSymbolName: "bird.fill", accessibilityDescription: "Homewing")
        item.menu = NSMenu()
        item.menu?.delegate = self

        panel = Panel(contentRect: .init(x: 0, y: 0, width: 620, height: 74), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        let host = NSHostingController(rootView: PanelView(model: model))
        host.sizingOptions = .preferredContentSize
        panel.contentViewController = host
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.isMovableByWindowBackground = true
        panel.hidesOnDeactivate = false
        panel.escape = { [weak self] in self?.escape() }
        model.changed = { [weak self] in DispatchQueue.main.async { self?.place() } }

        if model.engine.installed { model.engine.start() }
        // At login it stays out of the way. Opened by a person, it shows itself.
        let event = NSAppleEventManager.shared().currentAppleEvent
        if event?.paramDescriptor(forKeyword: keyAEPropData)?.enumCodeValue != keyAELaunchedAsLogInItem { showWindow() }
    }

    func applicationShouldHandleReopen(_: NSApplication, hasVisibleWindows _: Bool) -> Bool {
        showWindow()
        return false
    }

    func applicationWillTerminate(_: Notification) { model.engine.stop() }

    private func listenForKeys() {
        var kind = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        InstallEventHandler(GetApplicationEventTarget(), { _, _, me in
            Unmanaged<AppDelegate>.fromOpaque(me!).takeUnretainedValue().pressed()
            return noErr
        }, 1, &kind, Unmanaged.passUnretained(self).toOpaque(), nil)
        if let name = UserDefaults.standard.string(forKey: "shortcut"), let saved = Shortcut.all.first(where: { $0.id == name }) { return use(saved, chosen: false) }
        let first = Shortcut.all[0]
        guard first.rival != nil || first.switchesKeyboards else { return use(first, chosen: false) }
        use(Shortcut.all[1], chosen: false)
        if let rival = first.rival { model.clash = "\(rival) is open and uses Control + Space, so Homewing uses \(model.shortcut). To change that, quit \(rival) and pick Control + Space here." }
    }

    private func use(_ new: Shortcut, chosen: Bool) {
        if let old = hotKey { UnregisterEventHotKey(old) }
        hotKey = nil
        let ok = RegisterEventHotKey(UInt32(kVK_Space), UInt32(new.flags), EventHotKeyID(signature: 0x484F_4D45, id: 1), GetApplicationEventTarget(), 0, &hotKey) == noErr
        model.shortcut = new.id
        model.clash = !ok ? "macOS did not give Homewing this shortcut. Please pick another." : new.switchesKeyboards ? "macOS uses this one to switch keyboards. Please pick another."
            : new.rival.map { "\($0) is open and uses this shortcut too. Quit \($0), or pick another." } ?? ""
        if chosen { UserDefaults.standard.set(new.id, forKey: "shortcut") }
    }

    private func pressed() {
        guard model.isReady else { return showWindow() }
        let here = window?.isKeyWindow == true  // the window does the same things, so no panel on top of it
        if !here && !panel.isVisible { return show() }
        switch model.phase {
        case .listening: model.stop()
        case .working, .asking: if !here { panel.makeKeyAndOrderFront(nil) }
        default: model.listen()
        }
    }

    private func show() {
        place()
        panel.makeKeyAndOrderFront(nil)
        model.listen()
    }

    private func escape() {
        if model.busy { model.stop() }
        if model.phase != .working && model.phase != .asking { panel.orderOut(nil) }
    }

    /// Keeps the top edge where it is while the panel grows.
    private func place() {
        guard let screen = panel.isVisible ? panel.screen : NSScreen.screens.first(where: { $0.frame.contains(NSEvent.mouseLocation) }) ?? .main else { return }
        panel.contentView?.layoutSubtreeIfNeeded()
        let size = panel.contentViewController?.preferredContentSize ?? panel.frame.size
        let area = screen.visibleFrame
        let top = panel.isVisible ? panel.frame.maxY : area.maxY - area.height * 0.16
        let left = panel.isVisible ? panel.frame.minX : area.midX - 310
        panel.setFrame(.init(x: left, y: top - size.height, width: 620, height: size.height), display: true)
        panel.invalidateShadow()
        if model.phase == .asking && !panel.isVisible && window?.isVisible != true { panel.makeKeyAndOrderFront(nil) }
    }

    @objc private func showWindow() {
        if window == nil {
            let w = NSWindow(contentViewController: NSHostingController(rootView: MainView(model: model)))
            w.styleMask = [.titled, .closable, .miniaturizable]
            w.title = "Homewing"
            w.isReleasedWhenClosed = false
            w.layoutIfNeeded()  // it has no size to be centred by until then
            w.setContentSize(w.contentViewController!.view.fittingSize)
            w.center()
            window = w
        }
        panel.orderOut(nil)
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        window?.orderFrontRegardless()  // macOS may refuse to activate an app, and the window would stay behind others
    }

    /// Without these menus, copy, paste and quit have no keys.
    private func mainMenu() {
        let bar = NSMenu(), app = NSMenu(), edit = NSMenu(title: "Edit"), view = NSMenu(title: "Window")
        app.addItem(withTitle: "Hide Homewing", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "Quit Homewing", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        for (title, action, key) in [("Cut", #selector(NSText.cut(_:)), "x"), ("Copy", #selector(NSText.copy(_:)), "c"), ("Paste", #selector(NSText.paste(_:)), "v"), ("Select All", #selector(NSText.selectAll(_:)), "a")] {
            edit.addItem(withTitle: title, action: action, keyEquivalent: key)
        }
        view.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        for menu in [app, edit, view] { bar.addItem(withTitle: menu.title, action: nil, keyEquivalent: "").submenu = menu }
        NSApp.mainMenu = bar
    }

    // MARK: menu

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        func add(_ title: String, _ action: Selector, on: Bool? = nil, key: String? = nil) {
            let i = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
            i.target = self
            i.state = on == true ? .on : .off
            i.representedObject = key
        }
        if model.isReady {
            add("Ask Homewing   (\(model.shortcut))", #selector(menuAsk))
            menu.addItem(.separator())
            for (key, title) in switches {
                add(title, #selector(menuSwitch(_:)), on: model.settings[key] ?? false, key: key)
            }
            menu.addItem(.separator())
        }
        add(model.isReady ? "Open Homewing" : "Set Up Homewing…", #selector(showWindow))
        add("Homewing \(appVersion) on GitHub", #selector(menuSite))
        add("Quit Homewing", #selector(menuQuit))
    }

    @objc private func menuAsk() { show() }
    @objc private func menuSwitch(_ sender: NSMenuItem) { if let key = sender.representedObject as? String { model.set(key, sender.state == .off) } }
    @objc private func menuSite() { NSWorkspace.shared.open(URL(string: "https://github.com/jzhanger99/homewing")!) }
    @objc private func menuQuit() { NSApp.terminate(nil) }
}

@main
enum Main {
    static let delegate = AppDelegate()
    static func main() {
        NSApplication.shared.setActivationPolicy(.regular)
        NSApplication.shared.delegate = delegate
        NSApplication.shared.run()
    }
}
