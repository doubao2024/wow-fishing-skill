import AppKit
import CoreGraphics
import Darwin
import Foundation
import ScreenCaptureKit
import Vision

@main struct FishingVision {
    static func readText(in image: CGImage, region: CGRect, scale: Int) throws -> String {
        let window = CGSize(width: image.width, height: image.height)
        let pixels = CGRect(x: region.minX * window.width, y: region.minY * window.height,
                            width: region.width * window.width, height: region.height * window.height).integral
        guard let crop = image.cropping(to: pixels),
              let context = CGContext(data: nil, width: crop.width * scale, height: crop.height * scale,
                                      bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                      bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return "" }
        context.interpolationQuality = .high
        context.draw(crop, in: CGRect(x: 0, y: 0, width: context.width, height: context.height))
        guard let enlarged = context.makeImage() else { return "" }
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.recognitionLanguages = ["zh-Hans", "en-US"]
        request.usesLanguageCorrection = false
        try VNImageRequestHandler(cgImage: enlarged).perform([request])
        return (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
            .joined(separator: " ").replacingOccurrences(of: " ", with: "")
    }

    static func fishingSkill(in image: CGImage) throws -> (Int, Int)? {
        // The middle secondary profession on this game's Professions panel.
        let panel = CGRect(x: 0.137, y: 0.391, width: 0.090, height: 0.043)
        let text = try readText(in: image, region: panel, scale: 4)
        guard text.contains("钓鱼") || text.contains("釣魚") else { return nil }
        let numbers = CGRect(x: 0.1745, y: 0.4145, width: 0.0310, height: 0.0165)
        let digits = try readText(in: image, region: numbers, scale: 3)
        return parseSkill(digits) ?? parseSkill(text)
    }

    static func parseSkill(_ text: String) -> (Int, Int)? {
        let pattern = try! NSRegularExpression(pattern: "([0-9]{1,3})[/／]([0-9]{2,3})")
        let range = NSRange(text.startIndex..<text.endIndex, in: text)
        guard let match = pattern.firstMatch(in: text, range: range),
              let skillRange = Range(match.range(at: 1), in: text),
              let capRange = Range(match.range(at: 2), in: text),
              let skill = Int(text[skillRange]), let cap = Int(text[capRange]),
              [75, 150, 225, 300, 375, 450].contains(cap), (1...cap).contains(skill) else { return nil }
        return (skill, cap)
    }

    @MainActor
    static func main() async throws {
        _ = NSApplication.shared
        let output = FileHandle.standardOutput
        while let command = readLine() {
            guard ["snapshot", "snapshot skill", "snapshot cursor"].contains(command) else { break }
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
                let windows = content.windows.filter {
                    $0.owningApplication?.bundleIdentifier.lowercased() == "com.blizzard.worldofwarcraft"
                        && $0.windowLayer == 0 && $0.frame.width >= 640 && $0.frame.height >= 360
                }
                guard let window = windows.max(by: {
                    $0.frame.width * $0.frame.height < $1.frame.width * $1.frame.height
                }) else { throw CocoaError(.fileNoSuchFile) }
                let filter = SCContentFilter(desktopIndependentWindow: window)
                let config = SCStreamConfiguration()
                config.width = Int(window.frame.width.rounded())
                config.height = Int(window.frame.height.rounded())
                config.showsCursor = false
                config.ignoreShadowsSingleWindow = true
                let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
                let skill = command == "snapshot skill" ? try fishingSkill(in: image) : nil
                var cursorX = -1, cursorY = -1
                if command == "snapshot cursor", NSWorkspace.shared.frontmostApplication?.processIdentifier == window.owningApplication?.processID,
                   let cursor = CGEvent(source: nil)?.location, window.frame.contains(cursor) {
                    cursorX = Int((cursor.x - window.frame.minX) * Double(image.width) / window.frame.width)
                    cursorY = Int((cursor.y - window.frame.minY) * Double(image.height) / window.frame.height)
                }
                let stride = image.width * 4
                var data = Data(count: stride * image.height)
                let rendered = data.withUnsafeMutableBytes { buffer in
                    guard let context = CGContext(data: buffer.baseAddress, width: image.width, height: image.height,
                                                  bitsPerComponent: 8, bytesPerRow: stride,
                                                  space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                                  bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return false }
                    context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
                    return true
                }
                guard rendered else { throw CocoaError(.fileWriteUnknown) }
                output.write(Data("frame \(window.windowID) \(image.width) \(image.height) \(skill?.0 ?? 0) \(skill?.1 ?? 0) \(cursorX) \(cursorY)\n".utf8))
                output.write(data)
            } catch {
                output.write(Data("error \(error.localizedDescription.replacingOccurrences(of: "\n", with: " "))\n".utf8))
            }
        }
    }
}
