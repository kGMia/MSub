import XCTest
@testable import MSub

final class NativeQwenRepetitionTests: XCTestCase {
    func testShortLoopsRequireSustainedRepetition() {
        for (phrase, threshold) in [("啊", 8), ("你好", 5), ("谢谢你", 4)] {
            XCTAssertFalse(NativeQwenRepetition.hasPhraseLoop(String(repeating: phrase, count: threshold - 1)))
            XCTAssertTrue(NativeQwenRepetition.hasPhraseLoop(String(repeating: phrase + "，", count: threshold)))
        }
    }

    func testPromptUsesTargetsWhileCorrectionsRetainTheOriginalRules() {
        let options = NativeQwenService.Options(
            modelDirectory: URL(fileURLWithPath: "/tmp"), language: "zh",
            context: "人名，错词 => 正词；旧称->新称\nmlx=MLX", maxTokens: 64, lineCharacters: 18
        )
        XCTAssertEqual(options.promptContext, "人名, 正词, 新称, MLX")
        XCTAssertEqual(NativeHotwordCorrector.apply(to: "错词、旧称、mlx", context: options.context),
                       "正词、新称、MLX")
    }

    func testAppleSpeechLocalesAreExplicitForSupportedLanguages() {
        let expected: [(RecognitionLanguage, String)] = [
            (.zh, "zh-CN"), (.en, "en-US"), (.yue, "zh-HK"), (.ja, "ja-JP"), (.ko, "ko-KR"),
            (.fr, "fr-FR"), (.de, "de-DE"), (.es, "es-ES"), (.pt, "pt-BR"), (.it, "it-IT"),
            (.ru, "ru-RU"), (.ar, "ar-SA"), (.tr, "tr-TR"), (.vi, "vi-VN"), (.th, "th-TH"),
            (.indonesian, "id-ID"), (.nl, "nl-NL"), (.pl, "pl-PL"), (.sv, "sv-SE")
        ]
        for (language, identifier) in expected {
            XCTAssertEqual(language.appleSpeechLocale, Locale(identifier: identifier))
        }
    }

    func testSentenceLoopsIncludingPartialTail() {
        for text in [String(repeating: "これは同じ文章です。", count: 4),
                     "前置きです。" + String(repeating: "ありがとうございます。", count: 5) + "ありが",
                     String(repeating: "This is the same sentence. ", count: 4),
                     String(repeating: "这是同一个句子。", count: 4)] {
            XCTAssertTrue(NativeQwenRepetition.hasPhraseLoop(text), text)
        }
    }
    func testOrdinarySpeechAndBriefRepetitionAreKept() {
        for text in ["", "うんうんうん", "はい、はい。", String(repeating: "ありがとうございます。", count: 2),
                     "猫が来ました。犬も来ました。それから鳥も来ました。", String(repeating: "abcde", count: 4)] {
            XCTAssertFalse(NativeQwenRepetition.hasPhraseLoop(text), text)
        }
    }
    func testRejectEmptyOrStillLoopingRetry() {
        XCTAssertFalse(NativeQwenRepetition.acceptsRetry(" \n"))
        XCTAssertFalse(NativeQwenRepetition.acceptsRetry(String(repeating: "これは同じ文章です。", count: 4)))
        XCTAssertTrue(NativeQwenRepetition.acceptsRetry("明日は晴れです。"))
    }
}
