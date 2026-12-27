import XCTest
@testable import MSub

@MainActor
final class SubtitleEditHistoryTests: XCTestCase {
    @MainActor
    private final class Document {
        let manager = UndoManager()
        var text = "before"
        func apply(_ value: String) {
            let previous = text
            SubtitleEditHistory.register(manager: manager, target: self, title: "Edit") {
                $0.apply(previous)
            }
            text = value
        }
    }

    func testInverseRegistrationSupportsRedo() {
        let document = Document()
        document.manager.groupsByEvent = false
        document.manager.beginUndoGrouping()
        document.apply("after")
        document.manager.endUndoGrouping()
        document.manager.undo()
        XCTAssertEqual(document.text, "before")
        document.manager.redo()
        XCTAssertEqual(document.text, "after")
        XCTAssertEqual(document.manager.levelsOfUndo, 80)
    }

    func testDisabledRegistrationDoesNotCreateHistory() {
        let document = Document()
        document.manager.disableUndoRegistration()
        document.apply("imported")
        XCTAssertFalse(document.manager.canUndo)
    }
}
