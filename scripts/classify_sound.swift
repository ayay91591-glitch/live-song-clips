import Foundation
import CoreMedia
import SoundAnalysis

struct Window: Encodable {
    let start: Double
    let end: Double
    let scores: [String: Double]
}

final class Results: NSObject, SNResultsObserving {
    var windows: [Window] = []
    var failure: Error?

    func request(_ request: SNRequest, didProduce result: SNResult) {
        guard let result = result as? SNClassificationResult else { return }
        let groups = [
            "singing": ["singing", "choir_singing", "humming"],
            "music": ["music", "plucked_string_instrument", "guitar", "electric_guitar",
                      "acoustic_guitar", "guitar_strum", "keyboard_musical",
                      "bowed_string_instrument", "wind_instrument", "brass_instrument"],
            "reaction": ["applause", "clapping", "cheering", "laughter"],
            "crowd": ["crowd"],
            "speech": ["speech"]
        ]
        let scores = groups.mapValues { labels in
            labels.compactMap { result.classification(forIdentifier: $0)?.confidence }.max() ?? 0
        }
        windows.append(Window(start: result.timeRange.start.seconds,
                              end: result.timeRange.end.seconds, scores: scores))
    }

    func request(_ request: SNRequest, didFailWithError error: Error) {
        failure = error
    }
}

do {
    guard CommandLine.arguments.count == 2 else {
        FileHandle.standardError.write(Data("Usage: classify_sound.swift AUDIO_FILE\n".utf8))
        exit(2)
    }
    let analyzer = try SNAudioFileAnalyzer(url: URL(fileURLWithPath: CommandLine.arguments[1]))
    let request = try SNClassifySoundRequest(classifierIdentifier: .version1)
    request.overlapFactor = 0.5
    let results = Results()
    try analyzer.add(request, withObserver: results)
    analyzer.analyze()
    if let failure = results.failure { throw failure }
    FileHandle.standardOutput.write(try JSONEncoder().encode(results.windows))
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(1)
}
