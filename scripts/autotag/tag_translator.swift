// tag_translator.swift — macOS 26+. Translates English search terms with Apple's on-device
// Translation framework (no network, no API key). Languages must be installed in
// System Settings › General › Language & Region › Translation Languages.
//
// Build:  swiftc -O -parse-as-library scripts/autotag/tag_translator.swift -o scripts/autotag/.build/tag_translator
// stdin:  {"langs": ["de","tr"], "terms": ["christmas tree", "pumpkin"]}
// stdout: {"de": {"christmas tree": {"plain": "…", "context": "…"}}, "_skipped": {"xx": "unsupported"}}
// "context" translates "a collage with <term>" so ambiguous words get the right sense;
// scripts/autotag_assets.py strips the frame words back out.

import Foundation
import Translation

@main
struct TagTranslator {
    static func main() async {
        let input = FileHandle.standardInput.readDataToEndOfFile()
        guard let obj = try? JSONSerialization.jsonObject(with: input) as? [String: Any],
              let langs = obj["langs"] as? [String],
              let terms = obj["terms"] as? [String] else {
            FileHandle.standardError.write("bad input\n".data(using: .utf8)!)
            exit(2)
        }
        let source = Locale.Language(identifier: "en")
        let availability = LanguageAvailability()
        var output: [String: Any] = [:]
        var skipped: [String: String] = [:]

        for lang in langs {
            let target = Locale.Language(identifier: lang)
            let status = await availability.status(from: source, to: target)
            guard status == .installed else {
                skipped[lang] = status == .supported ? "not downloaded" : "unsupported"
                continue
            }
            let session = TranslationSession(installedSource: source, target: target)
            var requests: [TranslationSession.Request] = []
            for (i, term) in terms.enumerated() {
                requests.append(.init(sourceText: term, clientIdentifier: "p\(i)"))
                requests.append(.init(sourceText: "a collage with \(term)", clientIdentifier: "c\(i)"))
            }
            var byTerm: [String: [String: String]] = [:]
            // Batches keep memory and per-call latency reasonable.
            let batchSize = 200
            var start = 0
            while start < requests.count {
                let batch = Array(requests[start..<min(start + batchSize, requests.count)])
                start += batchSize
                do {
                    for r in try await session.translations(from: batch) {
                        guard let id = r.clientIdentifier, let idx = Int(id.dropFirst()) else { continue }
                        let key = id.hasPrefix("p") ? "plain" : "context"
                        byTerm[terms[idx], default: [:]][key] = r.targetText
                    }
                } catch {
                    skipped[lang] = "error: \(error.localizedDescription)"
                    break
                }
            }
            output[lang] = byTerm
            FileHandle.standardError.write("[translate] \(lang): \(byTerm.count) terms\n".data(using: .utf8)!)
        }
        output["_skipped"] = skipped
        let data = try! JSONSerialization.data(withJSONObject: output, options: [.sortedKeys])
        FileHandle.standardOutput.write(data)
    }
}
