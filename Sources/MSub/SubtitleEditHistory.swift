import Foundation

/// Common document undo registration for list, editor, timing and translation.
/// Restoration stays with the owner of the file binding; each inverse action
/// uses this same entry point, so redo follows the same policy as undo.
@MainActor
enum SubtitleEditHistory {
    static let maximumLevels = 80

    static func register<T: AnyObject>(
        manager: UndoManager?, target: T, title: String,
        restore: @escaping (T) -> Void
    ) {
        guard let manager, manager.isUndoRegistrationEnabled else { return }
        manager.levelsOfUndo = maximumLevels
        manager.registerUndo(withTarget: target, handler: restore)
        manager.setActionName(title)
    }
}
