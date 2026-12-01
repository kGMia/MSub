import SwiftUI

struct LipReadingRequest: Encodable, Sendable {
    let inputPath: String
    let autoSilence: Bool
    let start: String?
    let end: String?
    let lipSplit: Bool
    let targetUtterance: Double
    let beamSize: Int
    let ctcWeight: Double
    let reverseWeight: Double
    let topK: Int
}

struct LipReadingGatePayload: Decodable, Sendable {
    let totalFrames: Int?
    let faceDetectedFrames: Int?
    let faceRatio: Double?
    let marMean: Double?
    let marStd: Double?
    let passed: Bool?
    let reason: String?

    enum CodingKeys: String, CodingKey {
        case totalFrames = "total_frames"
        case faceDetectedFrames = "face_detected_frames"
        case faceRatio = "face_ratio"
        case marMean = "mar_mean"
        case marStd = "mar_std"
        case passed
        case reason
    }
}

struct LipReadingUtterancePayload: Decodable, Sendable {
    let index: Int
    let start: Double
    let end: Double
    let duration: Double
    let source: String?
    let lipGate: LipReadingGatePayload?
    let greedyDraft: String?
    let candidates: [String]?
    let selectedText: String?
    let refinedText: String?
    let error: String?

    enum CodingKeys: String, CodingKey {
        case index
        case start
        case end
        case duration
        case source
        case lipGate = "lip_gate"
        case greedyDraft = "greedy_draft"
        case candidates
        case selectedText = "selected_text"
        case refinedText = "refined_text"
        case error
    }
}

struct LipReadingMetaPayload: Decodable, Sendable {
    let engine: String?
    let lmLoaded: Bool?
    let adapterLoaded: Bool?

    enum CodingKeys: String, CodingKey {
        case engine
        case lmLoaded = "lm_loaded"
        case adapterLoaded = "adapter_loaded"
    }
}

struct LipReadingResponse: Decodable, Sendable {
    let meta: LipReadingMetaPayload?
    let results: [LipReadingUtterancePayload]
}

struct LipReadingStatusResponse: Decodable, Sendable, Equatable {
    let available: Bool
    let lipcnReady: Bool
    let sidecarUrl: String
    let startCommand: String
}

enum LipReadingRangeMode: String, CaseIterable, Identifiable {
    case manual
    case autoSilence

    var id: String { rawValue }
}

enum LipReadingMergeMode: String, CaseIterable, Identifiable {
    case merge
    case replaceRange

    var id: String { rawValue }
}

/// Sheet for running LipCN Chinese lip-reading on a muted range or auto-detected silences.
struct LipReadingSheet: View {
    let language: AppLanguage
    let fileName: String
    let mediaDuration: Double
    @Binding var rangeMode: LipReadingRangeMode
    @Binding var startText: String
    @Binding var endText: String
    @Binding var lipSplit: Bool
    @Binding var targetUtterance: Double
    @Binding var beamSize: Int
    @Binding var mergeMode: LipReadingMergeMode
    let sidecarStatus: LipReadingStatusResponse?
    let isCheckingSidecar: Bool
    let isRunning: Bool
    let statusMessage: String?
    let errorMessage: String?
    let onRefreshSidecar: () -> Void
    let onCopyStartCommand: (String) -> Void
    let onCancel: () -> Void
    let onConfirm: () -> Void

    @State private var didCopyStartCommand = false

    private var isChinese: Bool { language == .zh }

    private var effectiveStartCommand: String {
        let cmd = sidecarStatus?.startCommand.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return cmd.isEmpty ? "python3 scripts/lipcn_sidecar.py" : cmd
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                Image(systemName: "mouth")
                    .font(.title3)
                    .foregroundStyle(.tint)
                Text(isChinese ? "中文唇语补全 (LipCN)" : "Chinese Lip Reading (LipCN)")
                    .font(.title3.weight(.semibold))
            }

            Text(isChinese
                 ? "对「\(fileName)」的静音片段进行视觉唇语识别，并自动按嘴部停顿切分短句。"
                 : "Run visual lip reading on muted segments of \"\(fileName)\" with automatic mouth-pause splitting.")
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            sidecarStatusBanner

            VStack(alignment: .leading, spacing: 6) {
                Text(isChinese ? "识别范围" : "Target Range")
                    .font(.callout.weight(.medium))
                Picker("", selection: $rangeMode) {
                    Text(isChinese ? "指定时间段" : "Time Range").tag(LipReadingRangeMode.manual)
                    Text(isChinese ? "自动检测静音段" : "Auto Silence").tag(LipReadingRangeMode.autoSilence)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .disabled(isRunning)
            }

            if rangeMode == .manual {
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(isChinese ? "开始时间 (秒 或 MM:SS)" : "Start (sec or MM:SS)")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        TextField("36.6", text: $startText)
                            .textFieldStyle(.roundedBorder)
                            .disabled(isRunning)
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        Text(isChinese ? "结束时间 (秒 或 MM:SS)" : "End (sec or MM:SS)")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        TextField("1:40", text: $endText)
                            .textFieldStyle(.roundedBorder)
                            .disabled(isRunning)
                    }
                }
                if mediaDuration > 0 {
                    Text(isChinese
                         ? "视频总时长：\(SubtitleDocument.displayTime(mediaDuration))"
                         : "Media duration: \(SubtitleDocument.displayTime(mediaDuration))")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }

            Toggle(isChinese ? "按嘴部停顿自动切短句（推荐）" : "Auto-split short sentences by mouth pauses", isOn: $lipSplit)
                .disabled(isRunning)

            HStack(spacing: 14) {
                if lipSplit {
                    HStack(spacing: 6) {
                        Text(isChinese ? "目标短句" : "Target")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        TextField("6.0", value: $targetUtterance, format: .number.precision(.fractionLength(1)))
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 56)
                            .disabled(isRunning)
                        Text("s").font(.caption).foregroundStyle(.secondary)
                    }
                }
                HStack(spacing: 6) {
                    Text(isChinese ? "Beam 宽度" : "Beam Size")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Stepper("\(beamSize)", value: $beamSize, in: 10...60, step: 10)
                        .disabled(isRunning)
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                Text(isChinese ? "写入方式" : "Merge Mode")
                    .font(.callout.weight(.medium))
                Picker("", selection: $mergeMode) {
                    Text(isChinese ? "合并插入当前字幕" : "Merge into subtitles").tag(LipReadingMergeMode.merge)
                    Text(isChinese ? "替换重叠区间字幕" : "Replace overlapping cues").tag(LipReadingMergeMode.replaceRange)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .disabled(isRunning)
            }

            if isRunning {
                HStack(spacing: 8) {
                    MSubSpinner()
                        .controlSize(.small)
                    Text(statusMessage ?? (isChinese ? "正在进行嘴部追踪与 LipCN 推理，请稍候…" : "Tracking lips and running LipCN inference…"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            } else if let errorMessage, !errorMessage.isEmpty {
                Text(errorMessage)
                    .font(.caption)
                    .foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text(isChinese
                     ? "说明：自动使用 CNVSRC 2025 + CMLR 语言模型（若已安装）并保留 Top-3 候选，可在编辑器中一键切换。"
                     : "Uses CNVSRC 2025 + CMLR LM (if installed) and keeps Top-3 candidates for one-click switching in the editor.")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack {
                Spacer()
                Button(isChinese ? "取消" : "Cancel", role: .cancel, action: onCancel)
                    .keyboardShortcut(.cancelAction)
                    .disabled(isRunning)
                Button(isChinese ? "开始唇语识别" : "Run Lip Reading", action: onConfirm)
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
                    .disabled(isRunning || (rangeMode == .manual && (startText.trimmingCharacters(in: .whitespaces).isEmpty || endText.trimmingCharacters(in: .whitespaces).isEmpty)))
            }
        }
        .padding(20)
        .frame(width: 450)
    }

    private var sidecarStatusBanner: some View {
        HStack(spacing: 8) {
            if isCheckingSidecar {
                MSubSpinner()
                    .controlSize(.mini)
                Text(isChinese ? "正在检测 LipCN 侧车状态…" : "Checking LipCN sidecar…")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else if let status = sidecarStatus, status.available {
                Circle()
                    .fill(status.lipcnReady ? Color.green : Color.orange)
                    .frame(width: 8, height: 8)
                Text(status.lipcnReady
                     ? (isChinese ? "LipCN 侧车已连接（就绪）" : "LipCN sidecar connected (ready)")
                     : (isChinese ? "侧车已连接，但未检测到 LipCN 环境" : "Sidecar connected, LipCN env missing"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                Circle()
                    .fill(Color.orange)
                    .frame(width: 8, height: 8)
                Text(isChinese ? "LipCN 侧车未运行" : "LipCN sidecar offline")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer(minLength: 4)
                Button {
                    onCopyStartCommand(effectiveStartCommand)
                    didCopyStartCommand = true
                    Task {
                        try? await Task.sleep(for: .seconds(1.8))
                        didCopyStartCommand = false
                    }
                } label: {
                    Label(
                        didCopyStartCommand
                            ? (isChinese ? "已复制命令" : "Copied")
                            : (isChinese ? "复制启动命令" : "Copy Command"),
                        systemImage: didCopyStartCommand ? "checkmark" : "doc.on.doc"
                    )
                    .font(.caption2)
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .help(effectiveStartCommand)
            }

            if isCheckingSidecar || sidecarStatus?.available == true {
                Spacer(minLength: 4)
            }

            Button {
                onRefreshSidecar()
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.caption)
            }
            .buttonStyle(.borderless)
            .disabled(isCheckingSidecar || isRunning)
            .help(isChinese ? "重新检测侧车连接" : "Refresh sidecar status")
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(.quinary, in: RoundedRectangle(cornerRadius: 8))
    }
}
