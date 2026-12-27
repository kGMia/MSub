import AVFoundation
import Foundation

/// Keep the successful location, not a cached validation result. Each request
/// still asks Metal to open the library before it can enter MLX.
enum NativeMLXLibrarySearch {
    static func find(
        preferred: URL?,
        candidates: () -> [URL],
        load: (URL) -> Bool
    ) -> URL? {
        var visited = Set<URL>()
        func attempt(_ candidate: URL) -> URL? {
            let url = candidate.standardizedFileURL
            guard visited.insert(url).inserted else { return nil }
            var directory: ObjCBool = false
            guard FileManager.default.fileExists(atPath: url.path, isDirectory: &directory),
                  !directory.boolValue else { return nil }
            return load(url) ? url : nil
        }
        if let preferred, let result = attempt(preferred) { return result }
        for candidate in candidates() {
            if let result = attempt(candidate) { return result }
        }
        return nil
    }
}

/// Shared weight-directory integrity check for both native MLX and Python
/// backend model discovery. Rejects partial downloads, missing index shards,
/// path-traversal shard entries, and 0-byte weight files.
enum ModelDirectoryValidator {
    private struct WeightIndex: Decodable {
        let weight_map: [String: String]
    }

    static func isValidWeightDirectory(_ url: URL) -> Bool {
        let manager = FileManager.default
        guard manager.fileExists(atPath: url.appending(path: "config.json").path) else { return false }

        func hasNonEmptyWeightFile(_ file: URL) -> Bool {
            let values = try? file.resolvingSymlinksInPath().resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
            return values?.isRegularFile == true && (values?.fileSize ?? 0) > 0
        }

        let index = url.appending(path: "model.safetensors.index.json")
        if manager.fileExists(atPath: index.path) {
            guard let data = try? Data(contentsOf: index),
                  let weights = try? JSONDecoder().decode(WeightIndex.self, from: data),
                  !weights.weight_map.isEmpty else { return false }
            return Set(weights.weight_map.values).allSatisfy { name in
                !name.isEmpty && !name.contains("/") && !name.contains("..")
                    && hasNonEmptyWeightFile(url.appending(path: name))
            }
        }
        guard let files = try? manager.contentsOfDirectory(at: url, includingPropertiesForKeys: nil) else { return false }
        return files.contains { file in
            let ext = file.pathExtension.lowercased()
            return (ext == "safetensors" || ext == "npz")
                && !file.lastPathComponent.contains(/-\d+-of-\d+\.safetensors$/)
                && hasNonEmptyWeightFile(file)
        }
    }
}

/// Exclusive wall-clock stages for one native ASR attempt. Checkpoint waits are
/// separate from decoding; UI callback time is deliberately left unassigned.
struct NativeQwenDiagnostics: Sendable {
    enum Stage: String, Sendable {
        case preparation = "nativePreparation"
        case modelLoading
        case decoding = "recognition"
        case checkpoint = "nativeCheckpoint"
        case postprocessing
    }
    enum Outcome: Sendable { case running, completed, cancelled, failed }
    enum ModelCache: String, Sendable { case hit, miss }
    struct Snapshot: Sendable {
        let stages: [String: Double]
        let modelCache: ModelCache?
        let completedSegments: Int
        let totalSegments: Int
        let stage: Stage?
        let outcome: Outcome
    }

    private var stages: [String: Double] = [:]
    private var activeStage: Stage?
    private var startedAt: TimeInterval?
    private var terminal: Snapshot?
    var modelCache: ModelCache?
    var completedSegments = 0
    let totalSegments: Int

    init(totalSegments: Int) { self.totalSegments = totalSegments }

    mutating func transition(to stage: Stage?, at now: TimeInterval = ProcessInfo.processInfo.systemUptime) {
        guard terminal == nil else { return }
        if let activeStage, let startedAt {
            stages[activeStage.rawValue, default: 0] += max(0, now - startedAt)
        }
        activeStage = stage
        startedAt = stage == nil ? nil : now
    }

    func snapshot(stage: Stage?) -> Snapshot {
        terminal ?? Snapshot(stages: stages, modelCache: modelCache,
                             completedSegments: completedSegments, totalSegments: totalSegments,
                             stage: stage, outcome: .running)
    }

    mutating func finish(_ outcome: Outcome, at now: TimeInterval = ProcessInfo.processInfo.systemUptime) -> Snapshot {
        if let terminal { return terminal }
        transition(to: nil, at: now)
        let result = Snapshot(stages: stages, modelCache: modelCache,
                              completedSegments: completedSegments, totalSegments: totalSegments,
                              stage: nil, outcome: outcome)
        terminal = result
        return result
    }
}

/// Request-local and confined to the Qwen actor. Only copied Float samples
/// cross a decode await; the reusable AVFoundation buffer never does.
final class NativeQwenPCMReader {
    private let audio: AVAudioFile
    private let buffer: AVAudioPCMBuffer
    let ranges: [Range<Int>]

    init(audioURL: URL, segments: [SubtitleSegment]) throws {
        let audio = try AVAudioFile(forReading: audioURL)
        guard audio.processingFormat.sampleRate == 16000,
              audio.processingFormat.channelCount == 1 else { throw NativeQwenService.Failure.invalidAudio }
        let duration = Double(audio.length) / 16000
        var ranges: [Range<Int>] = []
        ranges.reserveCapacity(segments.count)
        for segment in segments {
            try Task.checkCancellation()
            ranges.append(try NativeQwenService.sampleRange(start: segment.start, end: segment.end, duration: duration))
        }
        // Every range has already passed the 30-second limit. Memory is bounded
        // by the longest segment, not the duration of the whole recording.
        guard let capacity = ranges.map(\.count).max(),
              let buffer = AVAudioPCMBuffer(pcmFormat: audio.processingFormat,
                                            frameCapacity: AVAudioFrameCount(capacity)) else {
            throw NativeQwenService.Failure.invalidAudio
        }
        self.audio = audio
        self.buffer = buffer
        self.ranges = ranges
    }

    func samples(in range: Range<Int>) throws -> [Float] {
        guard !range.isEmpty, range.lowerBound >= 0, range.upperBound <= Int(audio.length),
              range.count <= Int(buffer.frameCapacity) else { throw NativeQwenService.Failure.invalidSegment }
        if audio.framePosition != AVAudioFramePosition(range.lowerBound) {
            audio.framePosition = AVAudioFramePosition(range.lowerBound)
        }
        var samples: [Float] = []
        samples.reserveCapacity(range.count)
        while samples.count < range.count {
            try Task.checkCancellation()
            buffer.frameLength = 0
            try audio.read(into: buffer, frameCount: AVAudioFrameCount(range.count - samples.count))
            guard buffer.frameLength > 0, let channel = buffer.floatChannelData?[0] else {
                throw NativeQwenService.Failure.invalidAudio
            }
            samples.append(contentsOf: UnsafeBufferPointer(start: channel, count: Int(buffer.frameLength)))
        }
        return samples
    }
}

/// ASR consumes the exact prepared PCM/VAD timeline off the main actor,
/// using either native preparation or the Python fallback, one bounded segment at a time.

/// Owns AVFoundation state on a separate actor. Only owned Float arrays cross
/// the boundary; a caller may keep at most one read ahead of the GPU decoder.
actor NativeQwenAudioSource {
    nonisolated let ranges: [Range<Int>]
    private let reader: NativeQwenPCMReader

    init(audioURL: URL, segments: [SubtitleSegment]) throws {
        let reader = try NativeQwenPCMReader(audioURL: audioURL, segments: segments)
        self.reader = reader
        self.ranges = reader.ranges
    }

    func samples(in range: Range<Int>) throws -> [Float] {
        try Task.checkCancellation()
        return try reader.samples(in: range)
    }
}

/// A suspicion signal for a single bounded audio retry, not permission to delete
/// repeated speech. Keep equivalent to Python qwen_repetition.has_phrase_loop.
enum NativeQwenRepetition {
    static func hasPhraseLoop(_ text: String) -> Bool {
        let chars = Array(String(text.suffix(8192)).lowercased().unicodeScalars
            .filter { CharacterSet.alphanumerics.contains($0) }.suffix(4096))
        let count = chars.count
        guard count >= 8 else { return false }
        // Single-character runaway loop (>= 8 identical characters in a row).
        var singleRun = 0
        for index in 1..<count {
            singleRun = chars[index] == chars[index - 1] ? singleRun + 1 : 0
            if singleRun >= 7 { return true }
        }
        let maximum = min(80, count / 4)
        guard maximum >= 2 else { return false }
        for width in 2...maximum {
            var run = 0
            let needed: Int
            if width == 2 {
                needed = 8 // >= 5 consecutive copies (10 chars)
            } else if width == 3 {
                needed = 9 // >= 4 consecutive copies (12 chars)
            } else {
                needed = max(3 * width, 24 - width)
            }
            for index in width..<count {
                run = chars[index] == chars[index - width] ? run + 1 : 0
                if run >= needed { return true }
            }
        }
        return false
    }

    static func acceptsRetry(_ text: String) -> Bool {
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !hasPhraseLoop(text)
    }
}

/// Lightweight zero-latency 80 Hz high-pass filter + RMS/peak normalization
/// for native 16 kHz mono float audio (matches the backend speech clarity pass).
enum NativeAudioPreprocessor {
    static func preprocess(_ samples: [Float], sampleRate: Float = 16000) -> [Float] {
        guard !samples.isEmpty else { return samples }
        if let value = ProcessInfo.processInfo.environment["MSUB_AUDIO_PREPROCESS"],
           ["0", "false", "no", "off"].contains(value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) {
            return samples
        }
        let dt: Float = 1.0 / max(sampleRate, 1.0)
        let rc: Float = 1.0 / (2.0 * Float.pi * 80.0)
        let alpha: Float = rc / (rc + dt)

        var filtered = [Float](repeating: 0, count: samples.count)
        var prevIn: Float = samples[0]
        var prevOut: Float = 0
        var sumSq: Double = 0
        var peak: Float = 0
        for i in 0..<samples.count {
            let x = samples[i]
            let y = alpha * (prevOut + x - prevIn)
            prevIn = x
            prevOut = y
            filtered[i] = y
            sumSq += Double(y) * Double(y)
            let a = abs(y)
            if a > peak { peak = a }
        }

        let rms = Float(sqrt(sumSq / Double(samples.count)))
        guard rms > 1e-4, peak > 1e-4 else { return filtered }
        let targetRMS: Float = 0.08
        let maxGain: Float = 8.0
        let gain = min(maxGain, min(targetRMS / rms, 0.92 / peak))
        guard abs(gain - 1.0) > 0.05 else { return filtered }
        for i in 0..<filtered.count {
            filtered[i] = max(-0.98, min(0.98, filtered[i] * gain))
        }
        return filtered
    }
}

/// Handles explicit `wrong=>right` rules for native Swift ASR engines while
/// keeping clean target terms for prompt conditioning.
enum NativeHotwordCorrector {
    private static let separators = CharacterSet(charactersIn: "\r\n,，;；、\t")
    private static let ruleMarkers = ["=>", "->", "="]

    static func promptContext(from raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        let tokens = trimmed.components(separatedBy: separators)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        var terms: [String] = []
        for token in tokens {
            if let (_, dst) = splitRule(token) {
                terms.append(dst)
            } else {
                terms.append(token)
            }
        }
        return terms.joined(separator: ", ")
    }

    static func apply(to text: String, context: String) -> String {
        let trimmed = context.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !trimmed.isEmpty else { return text }
        var rules: [(src: String, dst: String)] = []
        for rawToken in trimmed.components(separatedBy: separators) {
            let token = rawToken.trimmingCharacters(in: .whitespacesAndNewlines)
            if let pair = splitRule(token) {
                rules.append(pair)
            }
        }
        guard !rules.isEmpty else { return text }
        rules.sort { $0.src.count > $1.src.count }
        var updated = text
        for rule in rules where updated.contains(rule.src) {
            updated = updated.replacingOccurrences(of: rule.src, with: rule.dst)
        }
        return updated
    }

    private static func splitRule(_ token: String) -> (src: String, dst: String)? {
        for marker in ruleMarkers {
            if let range = token.range(of: marker) {
                let src = String(token[..<range.lowerBound]).trimmingCharacters(in: .whitespacesAndNewlines)
                let dst = String(token[range.upperBound...]).trimmingCharacters(in: .whitespacesAndNewlines)
                if !src.isEmpty, !dst.isEmpty, src != dst {
                    return (src, dst)
                }
                return nil
            }
        }
        return nil
    }
}
