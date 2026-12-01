import AVFoundation
import CoreMedia
import Foundation
import Speech

enum AppleSpeechError: LocalizedError {
    case unsupportedLocale
    case modelUnavailable
    case audioFileUnreadable

    var errorDescription: String? {
        let raw = UserDefaults.standard.string(forKey: "huz.uiLanguage") ?? AppLanguage.systemDefault.rawValue
        let language = AppLanguage(rawValue: raw) ?? .systemDefault
        switch self {
        case .unsupportedLocale:
            return Copy.text("error.apple.unsupportedLocale", language: language)
        case .modelUnavailable:
            return Copy.text("error.apple.modelUnavailable", language: language)
        case .audioFileUnreadable:
            return Copy.text("error.apple.audioFileUnreadable", language: language)
        }
    }
}

enum AppleSpeechService {
    /// Transcribes an audio/video file with Apple's on-device SpeechAnalyzer.
    /// - Parameters:
    ///   - url: Local audio file URL (already in a format AVAudioFile can read).
    ///   - locale: Recognition locale; accepts equivalent supported locales only.
    ///   - timeOffset: Added to each cue's start/end (used when the source was clipped).
    ///   - maxCharsPerLine: Splits long utterances using word-level audioTimeRange when > 0.
    ///   - hotwordContext: Optional explicit `wrong=>right` rules applied after recognition.
    ///   - onProgress: Reports progress in `[0, 1]`. Best-effort.
    static func transcribe(
        url: URL,
        locale: Locale,
        timeOffset: Double = 0,
        fastResults: Bool = false,
        etiquetteFilter: Bool = false,
        maxCharsPerLine: Int = 18,
        hotwordContext: String = "",
        onProgress: @escaping @Sendable (Double) -> Void = { _ in }
    ) async throws -> [SubtitleCue] {
        try Task.checkCancellation()
        guard let supportedLocale = await SpeechTranscriber.supportedLocale(equivalentTo: locale) else {
            throw AppleSpeechError.unsupportedLocale
        }

        var transcriptionOptions: Set<SpeechTranscriber.TranscriptionOption> = []
        if etiquetteFilter { transcriptionOptions.insert(.etiquetteReplacements) }
        var reportingOptions: Set<SpeechTranscriber.ReportingOption> = []
        if fastResults { reportingOptions.insert(.fastResults) }

        let transcriber = SpeechTranscriber(
            locale: supportedLocale,
            transcriptionOptions: transcriptionOptions,
            reportingOptions: reportingOptions,
            attributeOptions: [.audioTimeRange]
        )

        if let installationRequest = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
            try await installationRequest.downloadAndInstall()
        }
        try Task.checkCancellation()

        let audioFile: AVAudioFile
        do {
            audioFile = try AVAudioFile(forReading: url)
        } catch {
            throw AppleSpeechError.audioFileUnreadable
        }

        let totalSeconds: Double = {
            let format = audioFile.processingFormat
            let frames = Double(audioFile.length)
            guard format.sampleRate > 0 else { return 0 }
            return frames / format.sampleRate
        }()

        let analyzer = SpeechAnalyzer(modules: [transcriber])

        let collector = ResultCollector(
            maxCharsPerLine: maxCharsPerLine,
            hotwordContext: hotwordContext
        )
        let resultsTask = Task {
            for try await result in transcriber.results {
                try Task.checkCancellation()
                await collector.append(
                    result: result,
                    timeOffset: timeOffset,
                    totalSeconds: totalSeconds,
                    onProgress: onProgress
                )
            }
        }

        do {
            try await withTaskCancellationHandler {
                try Task.checkCancellation()
                let lastSampleTime = try await analyzer.analyzeSequence(from: audioFile)
                if let lastSampleTime {
                    try await analyzer.finalizeAndFinish(through: lastSampleTime)
                } else {
                    await analyzer.cancelAndFinishNow()
                }
                try await resultsTask.value
                try Task.checkCancellation()
            } onCancel: {
                resultsTask.cancel()
                Task { await analyzer.cancelAndFinishNow() }
            }
        } catch {
            resultsTask.cancel()
            await analyzer.cancelAndFinishNow()
            _ = await resultsTask.result
            throw error
        }
        onProgress(1)
        return await collector.cues()
    }

    private actor ResultCollector {
        private static let sentenceBreakers: Set<Character> = [
            "。", "！", "？", "，", "；", "：", ".", "!", "?", ",", ";", ":"
        ]
        private let maxCharsPerLine: Int
        private let hotwordContext: String
        private var working: [SubtitleCue] = []

        init(maxCharsPerLine: Int, hotwordContext: String) {
            self.maxCharsPerLine = maxCharsPerLine
            self.hotwordContext = hotwordContext
        }

        func append(
            result: SpeechTranscriber.Result,
            timeOffset: Double,
            totalSeconds: Double,
            onProgress: @Sendable (Double) -> Void
        ) {
            let attributed = result.text
            let plain = String(attributed.characters).trimmingCharacters(in: .whitespacesAndNewlines)
            guard !plain.isEmpty else { return }

            let range = result.range
            let start = CMTimeGetSeconds(range.start)
            let end = CMTimeGetSeconds(range.end)
            guard start.isFinite, end.isFinite, end > start else { return }

            let pieces = splitByWordTiming(
                attributed: attributed,
                fallbackText: plain,
                fallbackStart: start,
                fallbackEnd: end
            )
            for piece in pieces {
                let corrected = NativeHotwordCorrector.apply(to: piece.text, context: hotwordContext)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                guard !corrected.isEmpty else { continue }
                let cueStart = max(0, piece.start + timeOffset)
                let cueEnd = max(cueStart + 0.05, piece.end + timeOffset)
                working.append(
                    SubtitleCue(
                        index: working.count + 1,
                        start: cueStart,
                        end: cueEnd,
                        text: corrected,
                        confidence: nil,
                        speaker: nil
                    )
                )
            }

            if totalSeconds > 0 {
                onProgress(min(0.99, end / totalSeconds))
            }
        }

        private func splitByWordTiming(
            attributed: AttributedString,
            fallbackText: String,
            fallbackStart: Double,
            fallbackEnd: Double
        ) -> [(text: String, start: Double, end: Double)] {
            let limit = maxCharsPerLine > 0 ? max(8, maxCharsPerLine) : 0
            guard limit > 0, fallbackText.count > limit else {
                return [(fallbackText, fallbackStart, fallbackEnd)]
            }

            var timedRuns: [(text: String, start: Double, end: Double)] = []
            for run in attributed.runs {
                let slice = String(attributed[run.range].characters)
                guard !slice.isEmpty else { continue }
                if let timeRange = run.audioTimeRange {
                    let s = CMTimeGetSeconds(timeRange.start)
                    let e = CMTimeGetSeconds(timeRange.end)
                    if s.isFinite, e.isFinite, e >= s {
                        timedRuns.append((slice, s, max(s, e)))
                        continue
                    }
                }
                if let last = timedRuns.last {
                    timedRuns[timedRuns.count - 1] = (last.text + slice, last.start, last.end)
                } else {
                    timedRuns.append((slice, fallbackStart, fallbackEnd))
                }
            }

            guard timedRuns.count > 1 else {
                return [(fallbackText, fallbackStart, fallbackEnd)]
            }

            var output: [(text: String, start: Double, end: Double)] = []
            var bufText = ""
            var bufStart: Double?
            var bufEnd = fallbackStart

            func flush() {
                let trimmed = bufText.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty, let s = bufStart {
                    output.append((trimmed, s, max(s + 0.05, bufEnd)))
                }
                bufText = ""
                bufStart = nil
            }

            for item in timedRuns {
                let trimmedBufCount = bufText.trimmingCharacters(in: .whitespacesAndNewlines).count
                let candidateCount = trimmedBufCount + item.text.count
                if trimmedBufCount > 0 && candidateCount > limit {
                    flush()
                }
                if bufStart == nil {
                    bufStart = item.start
                }
                bufText += item.text
                bufEnd = max(bufEnd, item.end)

                let trimmedNow = bufText.trimmingCharacters(in: .whitespacesAndNewlines)
                if let lastChar = trimmedNow.last,
                   Self.sentenceBreakers.contains(lastChar),
                   trimmedNow.count >= max(4, limit / 2) {
                    flush()
                }
            }
            flush()
            return output.isEmpty ? [(fallbackText, fallbackStart, fallbackEnd)] : output
        }

        func cues() -> [SubtitleCue] { working }
    }
}
