// Voice for AI Harness.app: dictation into the message box and spoken replies, all on this Mac.
//
// Speech to text is Apple's SpeechAnalyzer (macOS 26): SpeechTranscriber for the languages it knows, and
// DictationTranscriber for the others (Russian). Text to speech is AVSpeechSynthesizer, or /usr/bin/say for the Mac's
// system voice: that can be a Siri voice, which macOS does not offer to other apps. No audio leaves the Mac.
//
// The page (static/voice.js) posts {cmd, ...} to window.webkit.messageHandlers.voice and gets events back through
// window.onVoice({type, ...}):
//   init                      -> ready {dictation, lang, auto, en, ru, speed, voices: [{id, name, lang, quality}]}
//   voices                    -> voices {voices}, also sent when a voice is installed or removed
//   prefs {lang, auto, en, ru, speed}   remembered in UserDefaults (the page's origin changes at every launch); en and
//                                ru are voice ids ("" for automatic, en can be "system"), speed is -5 to 5
//   start {lang}              -> state {state: starting | downloading | listening}, text {text}, level {level}
//   stop                      -> final text, then done {text}; a failure gives error {message} instead
//   speak {text, run}, sample {lang, run}, hush -> speaking {active, run}; run tells the page which reading it is about

import AVFoundation
import Cocoa
import NaturalLanguage
import Speech
import WebKit

struct VoiceError: LocalizedError {
    let errorDescription: String?
    init(_ message: String) { errorDescription = message }
}

@MainActor
final class VoiceController: NSObject, WKScriptMessageHandler, AVSpeechSynthesizerDelegate {
    weak var web: WKWebView?
    private let defaults = UserDefaults.standard
    private let synth = AVSpeechSynthesizer()
    private var pending: [(text: String, system: Bool)] = []   // not handed to a synthesizer yet
    private var queued = Set<ObjectIdentifier>()   // utterances synth has not finished yet
    private var say: Process?                      // the system voice, while it speaks
    private var speaking = false                   // what the page was told
    private var run = 0                            // the page's number for what is being read
    private var dictation: AnyObject?              // the running Dictation (macOS 26 type)

    override init() {
        super.init()
        synth.delegate = self
        if #available(macOS 14, *) {
            NotificationCenter.default.addObserver(forName: AVSpeechSynthesizer.availableVoicesDidChangeNotification,
                                                   object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.sendVoices() }
            }
        }
    }

    private func emit(_ event: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: event),
              let json = String(data: data, encoding: .utf8) else { return }
        web?.evaluateJavaScript("window.onVoice && window.onVoice(\(json))", completionHandler: nil)
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, let args = message.body as? [String: Any],
              let cmd = args["cmd"] as? String else { return }
        switch cmd {
        case "init":
            reset()
            emit(["type": "ready", "dictation": canDictate, "lang": defaults.string(forKey: "voiceLang") ?? "en-US",
                  "auto": defaults.bool(forKey: "voiceAuto"), "speed": defaults.integer(forKey: "voiceSpeed"),
                  "en": defaults.string(forKey: "voiceEn") ?? "", "ru": defaults.string(forKey: "voiceRu") ?? "",
                  "voices": Self.naturalVoices()])
        case "voices": sendVoices()
        case "prefs":
            if let lang = args["lang"] as? String { defaults.set(lang, forKey: "voiceLang") }
            if let auto = args["auto"] as? Bool { defaults.set(auto, forKey: "voiceAuto") }
            if let id = args["en"] as? String { defaults.set(id, forKey: "voiceEn") }
            if let id = args["ru"] as? String { defaults.set(id, forKey: "voiceRu") }
            if let speed = args["speed"] as? Int { defaults.set(min(5, max(-5, speed)), forKey: "voiceSpeed") }
        case "start": startDictation(args["lang"] as? String ?? "en-US")
        case "stop": stopDictation()
        case "speak": speak(args["text"] as? String ?? "", run: args["run"] as? Int ?? 0)
        case "sample":
            hush()
            speak(args["lang"] as? String == "ru" ? "Привет! Так я буду читать ответы. Завтра обещают солнце."
                      : "Hi! This is how I will read your replies. Tomorrow looks sunny.", run: args["run"] as? Int ?? 0)
        case "hush": hush()
        default: break
        }
    }

    /// Microphone off and silence: the page was reloaded or the app is quitting.
    func reset() {
        #if compiler(>=6.2)
        if #available(macOS 26, *) { (dictation as? Dictation)?.cancel() }
        #endif
        dictation = nil
        hush()
    }

    // ---- dictation ----

    private var canDictate: Bool {
        #if compiler(>=6.2)
        if #available(macOS 26, *) { return true }
        #endif
        return false
    }

    private func startDictation(_ lang: String) {
        #if compiler(>=6.2)
        guard #available(macOS 26, *) else { return emit(["type": "error", "message": "Dictation needs macOS 26."]) }
        guard dictation == nil else { return }
        hush()   // do not transcribe our own voice
        let d = Dictation()
        dictation = d
        d.onEvent = { [weak self, weak d] event in
            guard let self = self, let d = d, self.dictation === d else { return }
            if let type = event["type"] as? String, type == "done" || type == "error" { self.dictation = nil }
            self.emit(event)
        }
        d.start(Locale(identifier: lang))
        #else
        emit(["type": "error", "message": "This copy was built without dictation support (needs Xcode 26 or newer)."])
        #endif
    }

    private func stopDictation() {
        #if compiler(>=6.2)
        if #available(macOS 26, *) { (dictation as? Dictation)?.stop() }
        #endif
    }

    // ---- spoken replies ----

    /// Adds text to what is being spoken. The voice follows the language of the text.
    func speak(_ text: String, run: Int) {
        guard !text.isEmpty, dictation == nil else { return }
        self.run = run
        if !speaking {
            speaking = true
            emit(["type": "speaking", "active": true, "run": run])
        }
        pending.append((text, defaults.string(forKey: "voiceEn") == "system" && Self.language(of: text) == "en-US"))
        pump()
    }

    /// Hands out what is pending, in order: the two synthesizers never talk at the same time.
    private func pump() {
        while let next = pending.first, say == nil {
            if next.system {
                guard queued.isEmpty else { return }
                // Everything up to the next change of voice in one go, so there is no gap between sentences.
                let batch = pending.prefix { $0.system }
                pending.removeFirst(batch.count)
                if !startSay(batch.map(\.text).joined(separator: "\n")) { batch.forEach { utter($0.text) } }
            } else {
                pending.removeFirst()
                utter(next.text)
            }
        }
        if speaking, say == nil, queued.isEmpty {
            speaking = false
            emit(["type": "speaking", "active": false, "run": run])
        }
    }

    private func utter(_ text: String) {
        let u = AVSpeechUtterance(string: text)
        u.voice = voice(for: text)
        u.rate = AVSpeechUtteranceDefaultSpeechRate + Float(defaults.integer(forKey: "voiceSpeed")) * 0.02
        queued.insert(ObjectIdentifier(u))
        synth.speak(u)
    }

    private func startSay(_ text: String) -> Bool {
        let p = Process(), input = Pipe()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/say")
        p.arguments = ["-f", "-"]   // text through stdin, so it is never taken for an option
        let speed = defaults.integer(forKey: "voiceSpeed")
        if speed != 0 { p.arguments! += ["-r", String(180 + speed * 14)] }
        p.standardInput = input
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        p.terminationHandler = { [weak self] done in
            DispatchQueue.main.async {
                guard let self = self, self.say === done else { return }
                self.say = nil
                self.pump()
            }
        }
        do { try p.run() } catch { return false }
        say = p
        // "[[...]]" would be read as a speech command.
        let data = Data((text.replacingOccurrences(of: "[[", with: "[ [") + "\n").utf8)
        DispatchQueue.global().async {
            try? input.fileHandleForWriting.write(contentsOf: data)
            try? input.fileHandleForWriting.close()
        }
        return true
    }

    func hush() {
        guard speaking else { return }
        speaking = false
        pending.removeAll()
        queued.removeAll()
        synth.stopSpeaking(at: .immediate)
        let p = say
        say = nil
        p?.terminate()
        emit(["type": "speaking", "active": false, "run": run])
    }

    private func sendVoices() { emit(["type": "voices", "voices": Self.naturalVoices()]) }

    /// The natural English and Russian voices (Premium, Enhanced), best first. The basic ones that come with macOS sound
    /// robotic and cannot be uninstalled, so they are not offered.
    static func naturalVoices() -> [[String: Any]] {
        AVSpeechSynthesisVoice.speechVoices()
            .filter { $0.quality != .default && ($0.language.hasPrefix("en") || $0.language.hasPrefix("ru")) }
            .sorted { ($1.quality.rawValue, $0.name, $0.language) < ($0.quality.rawValue, $1.name, $1.language) }
            .map { v in
                ["id": v.identifier, "name": v.name, "lang": v.language, "quality": v.quality == .premium ? "Premium" : "Enhanced"]
            }
    }

    /// The voice chosen in Settings for the text's language. With none chosen (or it was removed), the best installed
    /// one: a downloaded Premium or Enhanced voice, otherwise the Mac's default for the language.
    func voice(for text: String) -> AVSpeechSynthesisVoice? {
        let lang = Self.language(of: text)
        if let id = defaults.string(forKey: lang == "ru-RU" ? "voiceRu" : "voiceEn"), !id.isEmpty,
           let chosen = AVSpeechSynthesisVoice(identifier: id) { return chosen }
        let better = AVSpeechSynthesisVoice.speechVoices()
            .filter { $0.language == lang && $0.quality != .default }
            .max { $0.quality.rawValue < $1.quality.rawValue }
        return better ?? AVSpeechSynthesisVoice(language: lang)
    }

    private static func language(of text: String) -> String {
        let r = NLLanguageRecognizer()
        r.languageConstraints = [.english, .russian]
        r.processString(text)
        return r.dominantLanguage == .russian ? "ru-RU" : "en-US"
    }

    private func finished(_ id: ObjectIdentifier) {
        if queued.remove(id) != nil { pump() }
    }

    nonisolated func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish u: AVSpeechUtterance) {
        let id = ObjectIdentifier(u)
        DispatchQueue.main.async { self.finished(id) }
    }

    nonisolated func speechSynthesizer(_ s: AVSpeechSynthesizer, didCancel u: AVSpeechUtterance) {
        let id = ObjectIdentifier(u)
        DispatchQueue.main.async { self.finished(id) }
    }
}

#if compiler(>=6.2)

/// One press of the microphone button: microphone -> Transcriber -> events, until stop() or a long silence.
@available(macOS 26, *)
@MainActor
final class Dictation {
    var onEvent: (([String: Any]) -> Void)?
    private let mic = Microphone()
    private var transcriber: Transcriber?
    private var task: Task<Void, Never>?
    private var idle: Timer?
    private var lastHeard = Date()
    private var text = ""
    private var ended = false
    private static let idleLimit: TimeInterval = 45   // never leave the microphone on by accident

    func start(_ locale: Locale) {
        task = Task {
            do {
                try await self.run(locale)
                self.end(["type": "done", "text": self.text])
            } catch {
                self.end(["type": "error", "message": error.localizedDescription])
            }
        }
    }

    /// Microphone off; the words still being worked out arrive before "done".
    func stop() {
        guard !ended else { return }
        guard let t = transcriber, mic.running else {   // still starting or downloading: nothing to wait for
            if transcriber == nil { cancelWork(); end(["type": "done", "text": ""]) }
            return
        }
        mic.stop()
        idle?.invalidate()
        Task { await t.finish() }
    }

    func cancel() {
        ended = true
        cancelWork()
    }

    private func cancelWork() {
        mic.stop()
        idle?.invalidate()
        task?.cancel()
        if let t = transcriber { Task { await t.abandon() } }
    }

    private func end(_ event: [String: Any]) {
        guard !ended else { return }
        ended = true
        cancelWork()
        onEvent?(event)
    }

    private func run(_ locale: Locale) async throws {
        onEvent?(["type": "state", "state": "starting"])
        guard await AVCaptureDevice.requestAccess(for: .audio) else {
            throw VoiceError("AI Harness may not use the microphone. Allow it in System Settings → Privacy & Security → Microphone.")
        }
        let t = try await Transcriber(locale: locale) { [weak self] in
            Task { @MainActor in
                guard let self = self, !self.ended else { return }
                self.onEvent?(["type": "state", "state": "downloading"])
            }
        }
        guard !ended else { await t.abandon(); return }
        transcriber = t
        try mic.start(into: t, level: { [weak self] level in
            DispatchQueue.main.async {
                guard let self = self, !self.ended, self.mic.running else { return }
                self.onEvent?(["type": "level", "level": level])
            }
        }, interrupted: { [weak self] in
            DispatchQueue.main.async { self?.stop() }   // the input device changed: keep what was heard
        })
        onEvent?(["type": "state", "state": "listening"])
        lastHeard = Date()
        idle = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self = self, Date().timeIntervalSince(self.lastHeard) > Self.idleLimit else { return }
                self.stop()
            }
        }
        for try await heard in t.results {
            guard !ended else { return }
            text = heard
            lastHeard = Date()
            onEvent?(["type": "text", "text": text])
        }
    }
}

/// Audio buffers in, the whole transcript so far out.
@available(macOS 26, *)
final class Transcriber: @unchecked Sendable {
    /// The transcript so far: finished phrases plus the current guess for the last one.
    let results: AsyncThrowingStream<String, Error>
    private let analyzer: SpeechAnalyzer
    private let format: AVAudioFormat
    private let input: AsyncStream<AnalyzerInput>.Continuation
    private var converter: AVAudioConverter?   // used on the audio thread only

    init(locale: Locale, downloading: @escaping @Sendable () -> Void) async throws {
        let module: any SpeechModule
        // Look in the list: supportedLocale(equivalentTo:) also names languages (Russian) whose model never installs.
        let tag = locale.identifier(.bcp47)
        if SpeechTranscriber.isAvailable,
           let l = await SpeechTranscriber.supportedLocales.first(where: { $0.identifier(.bcp47) == tag }) {
            let m = SpeechTranscriber(locale: l, transcriptionOptions: [], reportingOptions: [.volatileResults], attributeOptions: [])
            module = m
            results = Self.transcript(m) { ($0.text, $0.isFinal) }
        } else if let l = await DictationTranscriber.supportedLocale(equivalentTo: locale) {
            let m = DictationTranscriber(locale: l, contentHints: [], transcriptionOptions: [.punctuation],
                                         reportingOptions: [.volatileResults], attributeOptions: [])
            module = m
            results = Self.transcript(m) { ($0.text, $0.isFinal) }
        } else {
            throw VoiceError("This Mac cannot transcribe \(locale.identifier).")
        }
        // Apple's model for the language, downloaded once and shared with the rest of macOS.
        if let request = try await AssetInventory.assetInstallationRequest(supporting: [module]) {
            if await AssetInventory.status(forModules: [module]) != .installed { downloading() }
            try await request.downloadAndInstall()
        }
        guard let f = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [module]) else {
            throw VoiceError("The speech model for \(locale.identifier) is not ready. Try again in a minute.")
        }
        format = f
        let (stream, continuation) = AsyncStream<AnalyzerInput>.makeStream()
        input = continuation
        analyzer = SpeechAnalyzer(modules: [module])
        try await analyzer.start(inputSequence: stream)
    }

    private static func transcript<M: SpeechModule>(_ module: M, _ read: @escaping @Sendable (M.Result) -> (AttributedString, Bool))
        -> AsyncThrowingStream<String, Error> {
        AsyncThrowingStream { out in
            let task = Task {
                var done = ""
                do {
                    for try await r in module.results {
                        let (piece, final) = read(r)
                        let all = join(done, String(piece.characters))
                        if final { done = all }
                        out.yield(all.trimmingCharacters(in: .whitespacesAndNewlines))
                    }
                    out.finish()
                } catch { out.finish(throwing: error) }
            }
            out.onTermination = { _ in task.cancel() }
        }
    }

    private static func join(_ a: String, _ b: String) -> String {
        guard let x = a.last, let y = b.first, !x.isWhitespace, !y.isWhitespace, !y.isPunctuation else { return a + b }
        return a + " " + b
    }

    /// Called on the audio thread.
    func feed(_ buffer: AVAudioPCMBuffer) {
        if converter == nil || converter!.inputFormat != buffer.format {
            converter = AVAudioConverter(from: buffer.format, to: format)
            converter?.primeMethod = .none
            // Microphone arrays show up as many channels; mixing those down can cancel to silence, so use the first.
            if buffer.format.channelCount > format.channelCount { converter?.channelMap = [0] }
        }
        guard let c = converter else { return }
        let capacity = AVAudioFrameCount((Double(buffer.frameLength) * format.sampleRate / buffer.format.sampleRate).rounded(.up)) + 16
        guard let out = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else { return }
        var given = false
        var error: NSError?
        c.convert(to: out, error: &error) { _, status in
            status.pointee = given ? .noDataNow : .haveData
            defer { given = true }
            return given ? nil : buffer
        }
        if error == nil, out.frameLength > 0 { input.yield(AnalyzerInput(buffer: out)) }
    }

    /// No more audio: finish the last phrase, then `results` ends. Gives up after a few seconds.
    func finish() async {
        input.finish()
        let guardTask = Task {
            try await Task.sleep(nanoseconds: 6_000_000_000)
            await analyzer.cancelAndFinishNow()
        }
        try? await analyzer.finalizeAndFinishThroughEndOfInput()
        guardTask.cancel()
    }

    func abandon() async {
        input.finish()
        await analyzer.cancelAndFinishNow()
    }
}

/// The default input device. Not tied to the main actor: the tap runs on the audio thread.
@available(macOS 26, *)
final class Microphone: @unchecked Sendable {
    private var engine: AVAudioEngine?
    private var observer: NSObjectProtocol?
    var running: Bool { engine != nil }

    func start(into transcriber: Transcriber, level: @escaping (Double) -> Void, interrupted: @escaping () -> Void) throws {
        let e = AVAudioEngine()
        let format = e.inputNode.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { throw VoiceError("No microphone found.") }
        e.inputNode.installTap(onBus: 0, bufferSize: 4096, format: format) { buffer, _ in
            transcriber.feed(buffer)
            level(Self.loudness(buffer))
        }
        e.prepare()
        do { try e.start() } catch {
            e.inputNode.removeTap(onBus: 0)
            throw VoiceError("Could not start the microphone: \(error.localizedDescription)")
        }
        engine = e
        observer = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: e, queue: nil) { _ in
            if !e.isRunning { interrupted() }
        }
    }

    func stop() {
        if let o = observer { NotificationCenter.default.removeObserver(o) }
        observer = nil
        engine?.inputNode.removeTap(onBus: 0)
        engine?.stop()
        engine = nil
    }

    /// 0 (silence) to 1 (loud), for the button's meter.
    private static func loudness(_ b: AVAudioPCMBuffer) -> Double {
        guard let p = b.floatChannelData?[0], b.frameLength > 0 else { return 0 }
        var sum: Float = 0
        for i in 0..<Int(b.frameLength) { sum += p[i * b.stride] * p[i * b.stride] }
        let db = 10 * log10(Double(sum) / Double(b.frameLength) + 1e-10)
        return min(1, max(0, (db + 60) / 50))
    }
}

#endif
