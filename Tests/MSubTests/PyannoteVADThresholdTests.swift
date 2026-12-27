import XCTest
@testable import MSub

final class PyannoteVADThresholdTests: XCTestCase {
    @MainActor
    func testDefaultThresholdAndFormFieldPassthrough() {
        let settings = TranscriptionSettings()
        settings.segmentMode = .vad
        settings.vadEngine = .pyannoteMLX

        XCTAssertTrue(settings.isPyannoteVADActive)
        XCTAssertEqual(settings.pyannoteVADThreshold, 0.5, accuracy: 0.0001)

        let previewFields = Dictionary(uniqueKeysWithValues: settings.formFields(includeOutput: false))
        XCTAssertEqual(previewFields["pyannote_vad_threshold"], "0.5")

        settings.pyannoteVADThreshold = 0.32
        let updatedFields = Dictionary(uniqueKeysWithValues: settings.formFields(includeOutput: false))
        XCTAssertEqual(updatedFields["pyannote_vad_threshold"], "0.32")

        settings.resetRecognitionDefaults()
        XCTAssertEqual(settings.pyannoteVADThreshold, 0.5, accuracy: 0.0001)
    }

    @MainActor
    func testBuiltInPresetsConfigurePyannoteThreshold() {
        let settings = TranscriptionSettings()

        XCTAssertEqual(settings.builtInPresetSnapshot(.balanced).pyannoteVADThreshold ?? -1, 0.5, accuracy: 0.0001)
        XCTAssertEqual(settings.builtInPresetSnapshot(.dialogue).pyannoteVADThreshold ?? -1, 0.45, accuracy: 0.0001)
        XCTAssertEqual(settings.builtInPresetSnapshot(.lowVoice).pyannoteVADThreshold ?? -1, 0.32, accuracy: 0.0001)
        XCTAssertEqual(settings.builtInPresetSnapshot(.noisy).pyannoteVADThreshold ?? -1, 0.65, accuracy: 0.0001)
        XCTAssertEqual(settings.builtInPresetSnapshot(.fastCut).pyannoteVADThreshold ?? -1, 0.55, accuracy: 0.0001)
        XCTAssertEqual(settings.builtInPresetSnapshot(.sensitive).pyannoteVADThreshold ?? -1, 0.36, accuracy: 0.0001)

        settings.applyPreset(.lowVoice)
        XCTAssertEqual(settings.pyannoteVADThreshold, 0.32, accuracy: 0.0001)
    }

    @MainActor
    func testLegacyPresetSnapshotWithoutPyannoteThresholdDefaultsToHalf() throws {
        let settings = TranscriptionSettings()
        settings.pyannoteVADThreshold = 0.32
        let encoded = try JSONEncoder().encode(settings.recognitionPresetSnapshot)
        var json = try XCTUnwrap(try JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        json.removeValue(forKey: "pyannoteVADThreshold")
        let legacyData = try JSONSerialization.data(withJSONObject: json)

        let decoded = try JSONDecoder().decode(RecognitionPresetSnapshot.self, from: legacyData)
        XCTAssertNil(decoded.pyannoteVADThreshold)

        settings.apply(snapshot: decoded)
        XCTAssertEqual(settings.pyannoteVADThreshold, 0.5, accuracy: 0.0001)
    }
}
