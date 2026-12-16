// vision_tagger.swift — macOS only. On-device Apple Vision labels + OCR text for asset images.
//
// Build once:  swiftc -O scripts/autotag/vision_tagger.swift -o scripts/autotag/.build/vision_tagger
// Usage:       vision_tagger [--ocr] < paths.txt  > results.jsonl
//   stdin:  one absolute image path per line
//   stdout: one JSON object per line: {"path":..., "labels":[{"id":"christmas_tree","c":0.91}], "text":["Merry Christmas"]}
// Driven by scripts/autotag_assets.py — you normally don't run this directly.

import Foundation
import Vision
import ImageIO

let wantsOCR = CommandLine.arguments.contains("--ocr")
let minConfidence: Float = 0.15   // Python side applies the real cut-offs

func cgImage(at path: String) -> CGImage? {
    let url = URL(fileURLWithPath: path) as CFURL
    guard let src = CGImageSourceCreateWithURL(url, nil) else { return nil }
    // Downsample: Vision works at ~300–1000 px anyway; keeps memory flat for big PNGs.
    let opts: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceThumbnailMaxPixelSize: 1024,
        kCGImageSourceCreateThumbnailWithTransform: true,
    ]
    guard let thumb = CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary) else { return nil }
    return flattenedOnWhite(thumb)
}

/// Stickers are transparent PNGs; Vision sees transparency as black, which hides dark art and
/// confuses the classifier. Composite onto white the way the store shows them.
func flattenedOnWhite(_ image: CGImage) -> CGImage? {
    guard image.alphaInfo != .none, image.alphaInfo != .noneSkipLast, image.alphaInfo != .noneSkipFirst else { return image }
    let w = image.width, h = image.height
    guard let ctx = CGContext(
        data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
        space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
    ) else { return image }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
    return ctx.makeImage() ?? image
}

func emit(_ obj: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
       let line = String(data: data, encoding: .utf8) {
        print(line)
        fflush(stdout)
    }
}

while let raw = readLine() {
    let path = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    if path.isEmpty { continue }
    guard let image = cgImage(at: path) else {
        emit(["path": path, "error": "unreadable"])
        continue
    }
    let classify = VNClassifyImageRequest()
    var requests: [VNRequest] = [classify]
    let ocr = VNRecognizeTextRequest()
    if wantsOCR {
        ocr.recognitionLevel = .accurate
        ocr.usesLanguageCorrection = true
        requests.append(ocr)
    }
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    do {
        try handler.perform(requests)
    } catch {
        emit(["path": path, "error": "vision: \(error.localizedDescription)"])
        continue
    }
    let labels: [[String: Any]] = (classify.results ?? [])
        .filter { $0.confidence >= minConfidence }
        .sorted { $0.confidence > $1.confidence }
        .prefix(25)
        .map { ["id": $0.identifier, "c": Double((Double($0.confidence) * 1000).rounded() / 1000)] }
    var text: [String] = []
    if wantsOCR {
        text = (ocr.results ?? [])
            .compactMap { $0.topCandidates(1).first }
            .filter { $0.confidence >= 0.5 }
            .map { $0.string }
    }
    emit(["path": path, "labels": labels, "text": text])
}
