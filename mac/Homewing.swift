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

    var hello: () -> [String: Any] = { ["do": "hello"] }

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
        say(hello())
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
    struct Line: Identifiable {
        let id = UUID()
        let mine: Bool
        let text: String
        let good: Bool
    }
    @Published var chat: [Line] = []
    @Published var open = false { didSet { if open != oldValue { changed() } } }  // the bar shows the conversation
    @Published var keep = UserDefaults.standard.object(forKey: "bar") as? Bool ?? true { didSet { UserDefaults.standard.set(keep, forKey: "bar"); changed() } }
    private var asked = Date.distantPast
    private var questionID = 0
    @Published var byName = false  // without a model on this Mac to tell requests from talk, the name is needed
    @Published var away = false  // during setup: the user wants an AI service, not a model on this Mac
    @Published var handsfree = false { didSet { if handsfree != oldValue { changed() } } }  // the microphone stays on
    @Published var stays = UserDefaults.standard.object(forKey: "stays") as? Bool ?? true { didSet { UserDefaults.standard.set(stays, forKey: "stays") } }
    @Published var offering = false { didSet { changed() } }  // asks once whether it may stay on
    @Published var starting = false { didSet { if starting != oldValue { changed() } } }  // getting ready for that can take some seconds
    var hears: Bool { handsfree || starting }
    @Published var loud = Date.distantPast  // its browser made sound while something was said without the name
    @Published var called = false  // it heard its name, and waits for the rest
    @Published var next = ""  // heard while something else was being done
    @Published var link = Link()
    @Published var steps: [String] = []
    @Published var signing = false
    @Published var answer = ""
    @Published var good = true
    @Published var question = (what: "", why: "")
    @Published var level = 0.0
    @Published var progress: (what: String, part: Double?)?
    @Published var trouble = ""
    @Published var missing: [String]? = nil
    @Published var settings: [String: Bool] = [:]
    @Published var service = "ollama"
    @Published var modelName = ""
    @Published var models: [String] = []
    private var gaveKey = false
    private var attempt = 0
    private var tried: [Int: String] = [:]  // the key of each try to connect, until it is known whether it works
    @Published var micOff = false
    @Published var shortcut = "Control + Space"
    @Published var clash = ""
    var choose: (Shortcut) -> Void = { _ in }
    let engine = Engine()
    var changed: () -> Void = {}

    var isReady: Bool { engine.installed && missing == [] && settings["browser"] == true }
    @Published var updating = false
    var isStarting: Bool { updating || engine.installed && missing == nil }
    var busy: Bool { phase == .listening || phase == .working || phase == .asking }

    init() {
        engine.hear = { [weak self] in self?.hear($0) }
        // After a crash the engine needs the key again before the next request.
        engine.hello = { [weak self] in
            guard let from = self?.service, from != "ollama", let key = Keychain.read(from), !key.isEmpty else { return ["do": "hello"] }
            return ["do": "hello", "service": from, "key": key]
        }
    }

    func hear(_ m: [String: Any]) {
        let text = m["text"] as? String ?? ""
        switch m["on"] as? String {
        case "state":
            // The engine keeps no keys. It gets this one from the keychain, once, and then says again how things are.
            if let from = m["service"] as? String, from != "ollama", m["keyed"] as? Bool == false, !gaveKey {
                gaveKey = true
                if let key = Keychain.read(from), !key.isEmpty { return engine.say(["do": "key", "service": from, "key": key]) }
            }
            missing = m["missing"] as? [String] ?? []
            settings = m.compactMapValues { $0 as? Bool }
            service = m["service"] as? String ?? "ollama"
            modelName = m["model"] as? String ?? ""
            models = m["models"] as? [String] ?? []
            if missing == [] { progress = nil }
            if !isReady && hears { rest() }  // the bar, with its red microphone, is gone then
        case "progress": progress = (m["what"] as? String ?? "", m["part"] as? Double)
        case "listening": phase = .listening
        case "level": level = m["v"] as? Double ?? 0
        case "heard":
            if text.isEmpty { phase = .resting; trouble = "I did not hear anything. Press \(shortcut) to try again, or type." } else { phase = .working; next = ""; trouble = ""; answer = ""; steps = []; say(text, mine: true) }
        case "step":
            phase = .working
            signing = false
            steps = Array((steps + [text]).suffix(4))
        case "note":  // the user has to sign in first, in a window of their own
            signing = true
            phase = .working
            say(text)
            open = true
        case "confirm":
            let what = m["what"] as? String ?? ""
            question = (what.prefix(1).uppercased() + what.dropFirst(), m["why"] as? String ?? "")
            asked = Date()
            questionID = m["id"] as? Int ?? 0
            phase = .asking
            open = true
        case "answer":
            signing = false
            answer = text
            good = m["ok"] as? Bool ?? true
            phase = .answered
            say(text, good: good)
            if settings["speak"] != true { open = true }
        case "error":
            if isReady, chat.last?.mine == true { say(text, good: false) } else { trouble = text }
            if isReady { open = true }
            progress = nil
            phase = .resting
        case "handsfree":
            starting = false
            handsfree = m["value"] as? Bool ?? false
            byName = m["name"] as? Bool ?? false
            called = false
            if let why = m["why"] as? String, !why.isEmpty { trouble = why; open = true }
        case "queued": next = text
        case "loud":
            loud = Date()
            DispatchQueue.main.asyncAfter(deadline: .now() + 6) { if Date().timeIntervalSince(self.loud) > 5.5 { self.loud = .distantPast } }
        case "called":
            called = true
            DispatchQueue.main.asyncAfter(deadline: .now() + 6) { self.called = false }
        case "connected":
            let this = m["try"] as? Int ?? 0
            if let key = tried.removeValue(forKey: this), !key.isEmpty { Keychain.write(m["service"] as? String ?? link.service, key) }
            if this == attempt { link = Link() }
            away = false
        case "unconnected":
            tried[m["try"] as? Int ?? 0] = nil
            if m["try"] as? Int == attempt { link.busy = false; link.trouble = text }
        case "idle":
            progress = nil
            signing = false
            next = ""
            if phase != .listening, chat.last?.mine == true { say("Stopped.") }
            if busy { phase = .resting }
        case "ended":
            progress = nil
            signing = false
            handsfree = false
            starting = false
            next = ""
            gaveKey = false
            if link.busy { link.busy = false; link.trouble = "Homewing stopped unexpectedly. Please try again." }
            if busy { phase = .resting; trouble = "Homewing stopped unexpectedly. Please try again." }
        default: break
        }
        changed()
    }

    private func clear() { signing = false; steps = []; answer = ""; trouble = ""; level = 0 }
    private func say(_ text: String, mine: Bool = false, good: Bool = true) { chat = Array((chat + [Line(mine: mine, text: text, good: good)]).suffix(40)) }

    /// The microphone button and the shortcut: on with one press, off with the next.
    func microphone() {
        if hears { return rest() }
        if phase == .listening { return stop() }
        guard stays else { return listen() }
        if !UserDefaults.standard.bool(forKey: "staysAgreed") { offering = true; open = true } else { stayOn() }
    }

    func stayOn() {
        UserDefaults.standard.set(true, forKey: "staysAgreed")
        offering = false
        withMicrophone {
            self.starting = true
            self.engine.say(["do": "handsfree", "value": true])
        }
    }

    func rest() { engine.say(["do": "handsfree", "value": false]) }

    func listen() {
        offering = false
        guard isReady, !busy, !hears else { return }
        clear()
        open = true
        withMicrophone {
            self.phase = .listening
            self.engine.say(["do": "listen"])
        }
        changed()
    }

    private func withMicrophone(_ go: @escaping () -> Void) {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: micOff = false; go()
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .audio) { yes in DispatchQueue.main.async { self.micOff = !yes; if yes { go() }; self.changed() } }
        default: micOff = true; open = true; changed()
        }
    }

    // ---- another AI service

    func connect(model: String? = nil) {
        guard !link.busy else { return }
        attempt += 1
        link.busy = true
        link.trouble = ""
        var m: [String: Any] = ["do": "connect", "service": link.service, "model": model ?? link.model, "try": attempt]
        if !link.key.isEmpty {
            tried[attempt] = link.key.trimmingCharacters(in: .whitespacesAndNewlines)
            m["key"] = tried[attempt]
        }
        if link.service == "openai-compatible" { m["url"] = link.url.trimmingCharacters(in: .whitespacesAndNewlines) }
        engine.say(m)
    }

    func pick(_ model: String) { link = Link(service: service); connect(model: model) }

    func cancel() {
        if link.busy { engine.say(["do": "unconnect"]) }
        link = Link(service: link.service)
    }

    func disconnect() {
        link = Link()
        Keychain.delete(service)
        engine.say(["do": "disconnect"])
    }

    func send() {
        let text = typed.trimmingCharacters(in: .whitespacesAndNewlines)
        if signing, !text.isEmpty { typed = ""; say(text, mine: true); return engine.say(["do": "ask", "text": text]) }
        guard isReady, !text.isEmpty, phase != .working, phase != .asking else { return }
        let wasListening = phase == .listening
        clear()
        typed = ""
        say(text, mine: true)
        open = true
        phase = .working
        if wasListening { engine.say(["do": "stop"]) }
        // The engine does one thing at a time, so give it a moment to put the microphone down.
        DispatchQueue.main.asyncAfter(deadline: .now() + (wasListening ? 0.4 : 0)) { self.engine.say(["do": "ask", "text": text]) }
        changed()
    }

    func signedIn() { engine.say(["do": "ask", "text": "I'm signed in"]) }

    func answer(_ yes: Bool) {
        // A click that was already on its way when the question came up is not a yes.
        guard !yes || Date().timeIntervalSince(asked) > 0.8 else { return }
        phase = .working
        engine.say(["do": "answer", "yes": yes, "id": questionID])
        changed()
    }

    func stop() { engine.say(["do": "stop"]) }
    func set(_ key: String, _ on: Bool) { engine.say(["do": "set", "key": key, "value": on]) }

    /// A newer app brings a newer engine. It changes no permission: that takes the button in the window.
    func update() {
        updating = true
        DispatchQueue.global().async {
            let problem: String? = { do { try self.engine.install(); return nil } catch { return error.localizedDescription } }()
            DispatchQueue.main.async {
                self.updating = false
                if let problem { self.hear(["on": "error", "text": problem]) } else { self.engine.start(); self.changed() }
            }
        }
    }

    /// `away`: the user wants an AI service, so the model for this Mac (most of the download) is left out.
    func prepare(away: Bool = false) {
        self.away = away
        trouble = ""
        progress = ("Setting up Homewing", nil)
        DispatchQueue.global().async {
            do {
                if !self.engine.installed { try self.engine.install() }
                DispatchQueue.main.async {
                    self.engine.start()
                    self.set("browser", true)  // the button says so
                    self.engine.say(["do": "prepare", "away": away])
                    AVCaptureDevice.requestAccess(for: .audio) { _ in }
                }
            } catch {
                DispatchQueue.main.async { self.hear(["on": "error", "text": error.localizedDescription]) }
            }
        }
    }
}

/// What the user fills in to connect an AI service.
struct Link {
    var service = "anthropic", key = "", url = "", model = ""
    var busy = false, trouble = ""
}

struct Service: Identifiable {
    let id: String, name: String, keys: String
    static let all = [
        Service(id: "anthropic", name: "Anthropic (Claude)", keys: "https://platform.claude.com/keys/api-keys"),
        Service(id: "openai", name: "OpenAI (GPT)", keys: "https://platform.openai.com/settings/organization/api-keys"),
        Service(id: "gemini", name: "Google (Gemini)", keys: "https://aistudio.google.com/apikey"),
        Service(id: "openrouter", name: "OpenRouter (many models)", keys: "https://openrouter.ai/keys"),
        Service(id: "deepseek", name: "DeepSeek", keys: "https://platform.deepseek.com/api_keys"),
        Service(id: "openai-compatible", name: "Another service", keys: ""),
    ]
    static func name(_ id: String) -> String { all.first { $0.id == id }?.name ?? id }
}

/// Keys are kept in the macOS keychain, and nowhere else.
enum Keychain {
    private static func item(_ service: String) -> [CFString: Any] {
        [kSecClass: kSecClassGenericPassword, kSecAttrService: "Homewing", kSecAttrAccount: service]
    }
    static func read(_ service: String) -> String? {
        var found: CFTypeRef?
        let ok = SecItemCopyMatching(item(service).merging([kSecReturnData: true]) { $1 } as CFDictionary, &found)
        return ok == errSecSuccess ? (found as? Data).flatMap { String(data: $0, encoding: .utf8) } : nil
    }
    static func write(_ service: String, _ key: String) {
        delete(service)
        SecItemAdd(item(service).merging([kSecValueData: Data(key.utf8), kSecAttrLabel: "Homewing: \(Service.name(service))"]) { $1 } as CFDictionary, nil)
    }
    static func delete(_ service: String) { SecItemDelete(item(service) as CFDictionary) }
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

// MARK: - The chat bar at the top of the screen

struct BarView: View {
    @ObservedObject var model: Model
    @FocusState private var typing: Bool
    private var halted: Bool { model.phase == .working || model.phase == .asking }
    private var hearing: Bool { model.handsfree || model.phase == .listening }
    private var prompt: String {
        switch model.phase {
        case .listening: return "Listening… or type here"
        case .working where model.signing: return "Waiting for you to sign in"
        case .working: return model.open ? "Working on it…" : model.steps.last.map { $0 + "…" } ?? "Working on it…"
        case .asking: return "Waiting for you"
        default: return model.updating ? "Updating…" : model.isStarting ? "Starting…" : model.starting ? "Getting ready to listen…" : model.called ? "Yes?" : model.handsfree ? (model.loud != .distantPast ? "A page is making sound. Start with “Homewing”." : model.byName ? "Listening. Start with “Homewing”." : "Listening. Just say what you need.") : "Ask Homewing…"
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            bar
            if model.open && (!model.chat.isEmpty || !model.trouble.isEmpty || model.micOff || model.offering || model.phase == .asking) {
                Divider()
                conversation
            }
        }
        .frame(width: model.open ? 540 : 420)
        .fixedSize(horizontal: false, vertical: true)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 24))
        .overlay(RoundedRectangle(cornerRadius: 24).strokeBorder(.separator))
        .frame(width: 540)  // the panel keeps one width, so that the bar stays in the middle
        .onAppear { typing = true }
        .onChange(of: model.phase) { typing = true }
        .onChange(of: model.typed) { if model.phase == .listening && !model.typed.isEmpty { model.stop() } }
    }

    private var bar: some View {
        HStack(spacing: 10) {
            Image(systemName: "bird.fill").foregroundStyle(Color.accentColor).accessibilityHidden(true)
            TextField(prompt, text: $model.typed)
                .textFieldStyle(.plain)
                .font(.system(size: 16))
                .focused($typing)
                .onSubmit(model.send)
                .disabled(halted || model.isStarting)
            if halted {
                ProgressView().controlSize(.small)
                Button("Stop", action: model.stop)
            }
            Button(action: model.microphone) {
                Image(systemName: hearing || model.starting ? "waveform" : "mic.fill")
                    .font(.system(size: 14, weight: .semibold))
                    .frame(width: 30, height: 30)
                    .foregroundStyle(hearing ? .white : .primary)
                    .background(Circle().fill(hearing ? AnyShapeStyle(Color.red) : AnyShapeStyle(.quaternary)))
                    .scaleEffect(hearing ? 1 + 0.18 * model.level : 1)
                    .animation(.easeOut(duration: 0.1), value: model.level)
            }
            .buttonStyle(.plain)
            .disabled(model.isStarting || halted && !model.hears)
            .help(hearing || model.starting ? "Press to stop listening (\(model.shortcut))" : "Talk (\(model.shortcut))")
            .accessibilityLabel(hearing || model.starting ? "Stop listening" : "Start listening")
            if !model.chat.isEmpty {
                Button { model.open.toggle() } label: {
                    Image(systemName: model.open ? "chevron.up" : "chevron.down").frame(width: 22, height: 30).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
                .accessibilityLabel(model.open ? "Fold up the chat" : "Show the chat")
            }
        }
        .padding(.leading, 16).padding(.trailing, 10)
        .frame(height: 48)
    }

    private var conversation: some View {
        VStack(alignment: .leading, spacing: 10) {
            if !model.chat.isEmpty {
                ScrollViewReader { scroll in
                    ScrollView {
                        VStack(spacing: 8) { ForEach(model.chat) { bubble($0).id($0.id) } }
                    }
                    .frame(maxHeight: 300)
                    .fixedSize(horizontal: false, vertical: true)
                    .defaultScrollAnchor(.bottom)
                    .onChange(of: model.chat.count) { if let last = model.chat.last { scroll.scrollTo(last.id, anchor: .bottom) } }
                }
            }
            if model.signing {
                Button("I’m signed in") { model.signedIn() }.controlSize(.large)
            } else if model.phase == .working, let step = model.steps.last {
                Label(step, systemImage: "arrow.right").foregroundStyle(.secondary).lineLimit(1)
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
            if !model.next.isEmpty { Label("Next: \(model.next)", systemImage: "clock").foregroundStyle(.secondary).lineLimit(1) }
            if model.offering {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Keep listening until you turn it off?").font(.headline)
                    Text("Say what you need, whenever you need it. Homewing acts on what is meant for it and ignores other talk. All of that is decided on this Mac, and no sound is saved. If it misses you, start with “Homewing”. Press the red microphone, or say “stop listening”, to turn it off.")
                        .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Button("Keep listening", action: model.stayOn).buttonStyle(.borderedProminent)
                        Button("Just this once", action: model.listen)
                    }
                }
            }
            if model.micOff {
                HStack {
                    Text("The microphone is off for Homewing. You can still type.").foregroundStyle(.secondary)
                    Button("Turn it on…", action: openMicrophoneSettings)
                }
            }
            if !model.trouble.isEmpty { Text(model.trouble).foregroundStyle(.secondary).textSelection(.enabled) }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func bubble(_ line: Model.Line) -> some View {
        HStack(spacing: 0) {
            if line.mine { Spacer(minLength: 60) }
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                if !line.good { Image(systemName: "exclamationmark.triangle").accessibilityLabel("Problem") }
                Text(line.text).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
            .padding(.horizontal, 13).padding(.vertical, 8)
            .foregroundStyle(line.mine ? .white : .primary)
            .background(line.mine ? AnyShapeStyle(Color.accentColor) : AnyShapeStyle(.quaternary), in: RoundedRectangle(cornerRadius: 17))
            if !line.mine { Spacer(minLength: 60) }
        }
    }
}

final class Panel: NSPanel {
    override var canBecomeKey: Bool { true }
    var escape: () -> Void = {}
    override func cancelOperation(_: Any?) { escape() }
}

/// Its buttons work with the first click, also while another app is in front.
final class BarHost: NSHostingView<BarView> {
    override func acceptsFirstMouse(for _: NSEvent?) -> Bool { true }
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
                    Text(model.isReady ? "Ask in the bar at the top of your screen, or press \(model.shortcut) and talk." : "Ask for something, and it uses a web browser for you.").foregroundStyle(.secondary)
                }
            }
            if model.isReady { home } else if let p = model.progress { working(p) } else if model.missing?.contains("key") == true || model.away && model.missing == ["model"] { connect } else { start }
            if !model.trouble.isEmpty && !model.isReady { Text(model.trouble).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true) }
        }
        .padding(28)
        .frame(width: 576)
        .fixedSize()
    }

    @ViewBuilder private var home: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Try one of these").font(.headline)
            ForEach(examples, id: \.self) { text in
                Button { model.typed = text; model.send() } label: { Label(text, systemImage: "arrow.up.right") }.buttonStyle(.link).disabled(model.busy)
            }
        }
        Divider()
        ServiceView(model: model)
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
                Toggle("Keep the chat bar at the top of the screen", isOn: $model.keep)
                Toggle("Keep listening until I turn it off", isOn: $model.stays)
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

    @ViewBuilder private var connect: some View {
        ServiceView(model: model, first: true)
        Button("Use a free model on this Mac instead") {
            model.cancel()
            model.service == "ollama" ? model.prepare() : model.disconnect()
        }.buttonStyle(.link)
    }

    private var updating: Bool { model.engine.installedBefore && model.missing?.contains("model") != true }

    @ViewBuilder private var start: some View {
        if model.service == "ollama" { line("lock.fill", "Private", "The AI runs on this Mac. Your voice and requests are not sent to an AI company, and there is nothing to pay.") }
        else { line("brain", "Your AI account", "\(sent(model.service)) They charge you for use. Your voice stays on this Mac.") }
        line("macwindow", "Its own browser", "It opens, reads, clicks and types there. It does not use your normal browser or its sign-ins. It asks before steps that look hard to undo.")
        if updating { line("arrow.down.circle.fill", "An update to finish", "Up to 300 MB. What you already have is kept.") }
        else { line("arrow.down.circle.fill", "One download", "About 5 GB the first time, for the AI, its browser and the parts that run it.") }
        Button { model.prepare() } label: { Text("Allow and set up").frame(maxWidth: .infinity) }
            .buttonStyle(.borderedProminent).controlSize(.large).keyboardShortcut(.defaultAction)
        if !updating {
            Button("I have an AI account (Claude, GPT, Gemini…) and want to use that instead") { model.prepare(away: true) }.buttonStyle(.link)
        }
    }

    @ViewBuilder private func working(_ p: (what: String, part: Double?)) -> some View {
        if let part = p.part { ProgressView(value: part) { Text(p.what) } currentValueLabel: { Text("\(Int(part * 100))%") } } else { ProgressView(value: nil as Double?) { Text(p.what) } }
        Text("You can keep using your Mac. If you close this window, setup goes on.").foregroundStyle(.secondary)
    }
}

/// Which AI does the thinking: the one on this Mac, or one from a company where the user has an account.
struct ServiceView: View {
    @ObservedObject var model: Model
    var first = false  // during setup there is nothing else to show yet
    @State private var connecting = false
    private var away: Bool { model.service != "ollama" }
    private var lost: Bool { model.missing?.contains("key") == true }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if !first {
                HStack {
                    Image(systemName: "brain").foregroundStyle(.secondary)
                    Text("AI model:")
                    if away && !lost && !model.models.isEmpty {
                        Picker("Model", selection: Binding(get: { model.modelName }, set: model.pick)) {
                            ForEach(model.models.contains(model.modelName) ? model.models : [model.modelName] + model.models, id: \.self) { Text($0) }
                        }.labelsHidden().fixedSize().disabled(model.link.busy || model.busy)
                    } else {
                        Text(away ? model.modelName : "On this Mac (free and private)")
                    }
                    Spacer()
                    if away { Button("Use this Mac instead", action: model.disconnect).disabled(model.busy) }
                    else { Button(connecting ? "Cancel" : "Connect another…") { connecting.toggle(); model.cancel() }.disabled(model.busy) }
                }
            }
            if lost { Text("Homewing has no key for \(Service.name(model.service)). Paste it again, or use this Mac instead.").foregroundStyle(.secondary) }
            else if away { Text("\(sent(model.service)) They charge you for use.").font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }
            if first || lost || connecting && !away { form }
            else if !model.link.trouble.isEmpty { Text(model.link.trouble).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true) }
        }
        .onAppear { if lost { model.link = Link(service: model.service) } }
        .onChange(of: model.service) { connecting = false }
    }

    private var form: some View {
        VStack(alignment: .leading, spacing: 10) {
            Group {
                Picker("Service", selection: $model.link.service) { ForEach(Service.all) { Text($0.name).tag($0.id) } }.fixedSize()
                if model.link.service == "openai-compatible" { TextField("Address, such as https://api.example.com/v1", text: $model.link.url) }
                if ["openai-compatible", "openrouter"].contains(model.link.service) { TextField("Model name (optional)", text: $model.link.model) }
                HStack {
                    SecureField(model.link.service == "openai-compatible" ? "API key (if it needs one)" : "Paste your API key", text: $model.link.key).onSubmit { model.connect() }
                    if let page = URL(string: Service.all.first { $0.id == model.link.service }?.keys ?? "") { WebLink(title: "Get a key", url: page) }
                }
            }.disabled(model.link.busy)
            Text("The key is kept in your Mac’s keychain. Your requests, and the text of the page open in Homewing’s own browser, will go to this company, which charges you for use. Your voice stays on this Mac. Connecting sends one tiny test request.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            HStack {
                Button("Connect") { model.connect() }.buttonStyle(.borderedProminent)
                    .disabled(model.link.busy || (model.link.service == "openai-compatible" ? model.link.url.isEmpty : model.link.key.isEmpty))
                if model.link.busy { ProgressView().controlSize(.small); Text("Checking…").foregroundStyle(.secondary); Button("Cancel", action: model.cancel) }
            }
            if !model.link.trouble.isEmpty { Text(model.link.trouble).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true) }
        }
        .textFieldStyle(.roundedBorder)
        .padding(12)
        .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 10))
    }
}

func sent(_ service: String) -> String { "Your requests, and the text of the page open in Homewing’s own browser, go to \(Service.name(service))." }

struct WebLink: View {
    let title: String, url: URL
    var body: some View { Button(title) { NSWorkspace.shared.open(url) }.buttonStyle(.link) }
}

let switches = [("browser", "May use its browser window"), ("speak", "Say answers aloud"), ("remember_tasks", "Remember finished tasks, to repeat them faster"),
                ("save_training_data", "Save examples on this Mac, to train a model")]

// MARK: - The app

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let model = Model()
    private var panel: Panel!
    private var host: BarHost!
    private var checked = false
    private var placed = false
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

        panel = Panel(contentRect: .init(x: 0, y: 0, width: 420, height: 48), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        host = BarHost(rootView: BarView(model: model))
        panel.contentView = host
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.level = .floating
        panel.isMovableByWindowBackground = true
        panel.hidesOnDeactivate = false
        panel.escape = { [weak self] in self?.escape() }
        model.changed = { [weak self] in DispatchQueue.main.async { self?.update() } }

        // Nobody is there to talk to it: the microphone goes off when the Mac sleeps or is locked.
        let off: (Notification) -> Void = { [weak self] _ in if self?.model.hears == true { self?.model.rest() } }
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.willSleepNotification, object: nil, queue: .main, using: off)
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.sessionDidResignActiveNotification, object: nil, queue: .main, using: off)
        DistributedNotificationCenter.default().addObserver(forName: .init("com.apple.screenIsLocked"), object: nil, queue: .main, using: off)

        if model.engine.installed { model.engine.start() } else if model.engine.installedBefore { model.update() }
        update()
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
        if model.hears || model.phase == .listening { return model.microphone() }
        show()
    }

    /// Opens the bar for typing, and listens unless it is in the middle of something.
    private func show() {
        model.open = true
        update()
        panel.makeKeyAndOrderFront(nil)
        if !model.busy { model.microphone() }
    }

    private func escape() {
        if model.busy { model.stop() }
        if model.phase == .working || model.phase == .asking { return }
        model.offering = false
        model.open = false
        panel.orderOut(nil)  // gives the keyboard back to the app in front
        update()
    }

    /// Shows or hides the bar, and lets it grow downwards from where it is.
    private func update() {
        if !checked, !model.isStarting {  // after a start: is there anything left to set up?
            checked = true
            if !model.isReady { showWindow() }
        }
        guard model.isStarting || model.isReady, model.keep || model.open || model.busy || model.hears else { return panel.orderOut(nil) }
        // Folded up, it stays off full-screen films and slides.
        panel.collectionBehavior = model.open ? [.canJoinAllSpaces, .fullScreenAuxiliary] : [.canJoinAllSpaces]
        host.layoutSubtreeIfNeeded()
        let size = host.fittingSize, old = panel.frame
        if !panel.isVisible && !placed {
            guard let area = NSScreen.main?.visibleFrame else { return }
            placed = true
            panel.setFrame(.init(x: area.midX - size.width / 2, y: area.maxY - 6 - size.height, width: size.width, height: size.height), display: true)
        } else if size != old.size {
            panel.setFrame(.init(x: old.midX - size.width / 2, y: old.maxY - size.height, width: size.width, height: size.height), display: true)
        }
        panel.invalidateShadow()
        if !panel.isVisible { panel.orderFrontRegardless() }
    }

    func applicationDidChangeScreenParameters(_: Notification) {
        placed = false
        panel.orderOut(nil)
        update()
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
            add(model.hears ? "Stop listening   (\(model.shortcut))" : "Ask Homewing   (\(model.shortcut))", #selector(menuAsk))
            menu.addItem(.separator())
            for (key, title) in switches {
                add(title, #selector(menuSwitch(_:)), on: model.settings[key] ?? false, key: key)
            }
            add("Keep the chat bar at the top of the screen", #selector(menuKeep), on: model.keep)
            menu.addItem(.separator())
        }
        add(model.isReady ? "Open Homewing" : "Set Up Homewing…", #selector(showWindow))
        add("Homewing \(appVersion) on GitHub", #selector(menuSite))
        add("Quit Homewing", #selector(menuQuit))
    }

    @objc private func menuAsk() { pressed() }
    @objc private func menuKeep() { model.keep.toggle() }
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
