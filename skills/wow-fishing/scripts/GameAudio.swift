import CoreHaptics
import CoreMedia
import Darwin
import Foundation
import GameController
import ScreenCaptureKit

func logMessage(_ message: String) {
    FileHandle.standardError.write(Data((message + "\n").utf8))
}

final class GameAudio: NSObject, SCStreamOutput, SCStreamDelegate {
    private var firstBuffer = true

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sample.isValid, let block = sample.dataBuffer,
              block.dataLength > 0, let format = sample.formatDescription?.audioStreamBasicDescription else { return }
        guard format.mFormatID == kAudioFormatLinearPCM, format.mFormatFlags & kAudioFormatFlagIsFloat != 0,
              format.mBitsPerChannel == 32, format.mChannelsPerFrame == 1, format.mSampleRate == 16000 else {
            logMessage("Unexpected game audio format: \(format)")
            exit(2)
        }
        var data = Data(count: block.dataLength)
        let status = data.withUnsafeMutableBytes { bytes in
            CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: bytes.count, destination: bytes.baseAddress!)
        }
        guard status == noErr else { return }
        if firstBuffer {
            firstBuffer = false
            logMessage("Game audio connected (16 kHz mono)")
        }
        FileHandle.standardOutput.write(data)
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        logMessage("Game audio stopped: \(error.localizedDescription)")
        exit(2)
    }
}

@main struct GameListener {
    @MainActor
    static func makeHaptics() async throws -> (GCController, CHHapticEngine) {
        // Allow time for GameController to publish an already paired controller.
        var controllers = GCController.controllers()
        for _ in 0..<15 where controllers.isEmpty {
            try await Task.sleep(nanoseconds: 200_000_000)
            controllers = GCController.controllers()
        }
        guard let pad = controllers.first(where: { $0.vendorName?.localizedCaseInsensitiveContains("Xbox") == true }),
              let engine = pad.haptics?.createEngine(withLocality: .handles) else {
            logMessage("Xbox controller with grip haptics unavailable.")
            throw NSError(domain: "FishingController", code: 1)
        }
        try await engine.start()
        logMessage("Controller ready: \(pad.vendorName ?? "Xbox")")
        return (pad, engine)
    }

    @MainActor
    static func main() async throws {
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: false)
        guard let game = content.applications.first(where: { $0.bundleIdentifier.lowercased() == "com.blizzard.worldofwarcraft" }),
              let firstDisplay = content.displays.first else {
            logMessage("Open World of Warcraft before starting the listener.")
            exit(1)
        }
        let gameWindow = content.windows.filter { $0.owningApplication?.processID == game.processID && $0.windowLayer == 0 }
            .max { $0.frame.width * $0.frame.height < $1.frame.width * $1.frame.height }
        func overlap(_ display: SCDisplay, _ window: SCWindow) -> CGFloat {
            let rect = display.frame.intersection(window.frame)
            return rect.isNull ? 0 : rect.width * rect.height
        }
        let display = gameWindow.flatMap { window in
            content.displays.max { overlap($0, window) < overlap($1, window) }
        } ?? firstDisplay
        let haptics = CommandLine.arguments.contains("--audio-only") ? nil : try await makeHaptics()
        let pulse = CHHapticEvent(eventType: .hapticContinuous, parameters: [
            CHHapticEventParameter(parameterID: .hapticIntensity, value: 0.9),
            CHHapticEventParameter(parameterID: .hapticSharpness, value: 0.55)
        ], relativeTime: 0, duration: 0.24)
        let pattern = try CHHapticPattern(events: [pulse], parameters: [])
        let filter = SCContentFilter(display: display, including: [game], exceptingWindows: [])
        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.sampleRate = 16000
        config.channelCount = 1
        config.width = 4
        config.height = 4
        config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
        config.showsCursor = false
        let receiver = GameAudio()
        let stream = SCStream(filter: filter, configuration: config, delegate: receiver)
        try stream.addStreamOutput(receiver, type: .audio, sampleHandlerQueue: DispatchQueue(label: "wow.audio"))
        try await stream.startCapture()
        var player: CHHapticPatternPlayer?
        for try await command in FileHandle.standardInput.bytes.lines {
            guard command == "pulse", let engine = haptics?.1 else { continue }
            do {
                try await engine.start()
                player = try engine.makePlayer(with: pattern)
                try player?.start(atTime: CHHapticTimeImmediate)
                logMessage("Xbox pulse sent")
            } catch {
                logMessage("Xbox pulse failed: \(error.localizedDescription)")
            }
        }
        try await stream.stopCapture()
        withExtendedLifetime((receiver, haptics, player)) {}
        try await haptics?.1.stop()
    }
}
