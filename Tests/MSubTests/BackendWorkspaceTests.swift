import Foundation
import XCTest
@testable import MSub

@MainActor
final class BackendWorkspaceTests: XCTestCase {
    func testModelDiscoveryRejectsIncompleteDownloads() throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let backend = BackendService()
        try Data("{}".utf8).write(to: directory.appending(path: "config.json"))
        let first = directory.appending(path: "model-00001-of-00002.safetensors")
        let second = directory.appending(path: "model-00002-of-00002.safetensors")
        try Data([1]).write(to: first)
        XCTAssertFalse(backend.isValidModelDirectory(directory))
        let index = directory.appending(path: "model.safetensors.index.json")
        let contents = #"{"weight_map":{"a":"model-00001-of-00002.safetensors","b":"model-00002-of-00002.safetensors"}}"#
        try Data(contents.utf8).write(to: index)
        XCTAssertFalse(backend.isValidModelDirectory(directory))
        try Data().write(to: second)
        XCTAssertFalse(backend.isValidModelDirectory(directory))
        try Data([2]).write(to: second)
        XCTAssertTrue(backend.isValidModelDirectory(directory))
        XCTAssertTrue(ModelDirectoryValidator.isValidWeightDirectory(directory))
        let traversal = #"{"weight_map":{"a":"../model-00001-of-00002.safetensors"}}"#
        try Data(traversal.utf8).write(to: index)
        XCTAssertFalse(ModelDirectoryValidator.isValidWeightDirectory(directory))
        try Data("{}".utf8).write(to: index)
        XCTAssertFalse(backend.isValidModelDirectory(directory))
    }

    func testPackagedBackendWinsOverEnclosingCheckout() throws {
        let root = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        func backend(_ path: URL) throws -> URL {
            try FileManager.default.createDirectory(at: path.appending(path: "src/huz_subtitle"), withIntermediateDirectories: true)
            try Data().write(to: path.appending(path: "pyproject.toml"))
            try Data().write(to: path.appending(path: "src/huz_subtitle/web.py"))
            return path
        }
        let checkout = try backend(root)
        let bundle = try backend(root.appending(path: "Derived/MSub.app/Contents/Resources/backend"))
        let executable = root.appending(path: "Derived/MSub.app/Contents/MacOS")
        XCTAssertEqual(BackendService.resolveWorkspaceRoot(explicit: nil, bundled: bundle, candidates: [executable])?.path, bundle.path)
        // Explicit development overrides and unbundled CLI discovery still work.
        XCTAssertEqual(BackendService.resolveWorkspaceRoot(explicit: checkout, bundled: bundle, candidates: [executable])?.path, checkout.path)
        XCTAssertEqual(BackendService.resolveWorkspaceRoot(explicit: nil, bundled: nil, candidates: [executable])?.path, checkout.path)
        XCTAssertEqual(BackendService.resolveWorkspaceRoot(explicit: root.appending(path: "missing"), bundled: bundle, candidates: [])?.path, bundle.path)
    }
}
