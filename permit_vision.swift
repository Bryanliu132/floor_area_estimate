import CoreGraphics
import Foundation
import ImageIO
import Vision

struct TextLine: Codable {
    let text: String
    let x: Double
    let y: Double
    let height: Double
    let width: Double
}

// Older blue stamps can cause Vision to merge the handwriting with printed characters.
func stampReadings(_ image: CGImage, region: CGRect, scale: Int, angle: Double = 0,
                   threshold: Int? = nil, removeRule: Bool = false, interpolation: CGInterpolationQuality = .high, language: String) throws -> [String] {
    let frame = CGRect(x: 0, y: 0, width: image.width, height: image.height)
    let rounded = CGRect(x: region.minX.rounded(), y: region.minY.rounded(),
                         width: region.width.rounded(), height: region.height.rounded())
    guard let crop = image.cropping(to: frame.intersection(rounded)) else { return [] }
    let padding = angle == 0 ? 0 : 100
    let w = crop.width * scale + padding, h = crop.height * scale + padding
    guard let canvas = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                                 space: CGColorSpaceCreateDeviceGray(),
                                 bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return [] }
    canvas.setFillColor(gray: 1, alpha: 1)
    canvas.fill(CGRect(x: 0, y: 0, width: w, height: h))
    canvas.interpolationQuality = interpolation
    canvas.translateBy(x: Double(w) / 2, y: Double(h) / 2)
    canvas.rotate(by: angle * .pi / 180)
    canvas.draw(crop, in: CGRect(x: -Double(crop.width * scale) / 2, y: -Double(crop.height * scale) / 2,
                                width: Double(crop.width * scale), height: Double(crop.height * scale)))
    if let pixels = canvas.data?.assumingMemoryBound(to: UInt8.self) {
        let stride = canvas.bytesPerRow
        if removeRule {
            for y in 0..<h {
                let row = pixels + y * stride
                let dark = (0..<w).filter { row[$0] < 155 }.count
                // A printed rule crosses almost the whole field. Handwriting does not.
                if dark > w * 2 / 3 {
                    for x in 0..<w { row[x] = 255 }
                }
            }
        }
        if let threshold {
            for index in 0..<(stride * h) {
                pixels[index] = Int(pixels[index]) < threshold ? 0 : 255
            }
        }
    }
    guard let bitmap = canvas.makeImage() else { return [] }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = language == "zh-Hant" ? ["zh-Hant", "en-US"] : ["en-US"]
    request.usesLanguageCorrection = false
    try VNImageRequestHandler(cgImage: bitmap).perform([request])
    return recognizedLines(request).map(\.text)
}

func recoverHandwrittenStamp(_ image: CGImage, lines: [TextLine]) throws -> [TextLine] {
    let width = Double(image.width), height = Double(image.height)
    var results: [TextLine] = []
    for prefix in lines where prefix.text.contains("使字第") && prefix.y < 0.25 {
        let row = lines.filter { $0.x > prefix.x && abs($0.y - prefix.y) < prefix.height * 0.5 }
            .sorted { $0.x < $1.x }
        guard let suffix = row.first(where: { $0.text == "號" }),
              let fragment = row.first(where: { $0.x < suffix.x }) else { continue }
        let unit = prefix.height * height
        let left = prefix.x * width - unit * 1.85
        let stamp = CGRect(x: left, y: (1 - prefix.y) * height - unit * 0.73,
                           width: suffix.x * width + unit * 0.72 - left, height: unit * 1.35)
        var years: [String: Int] = [:]
        for angle in [-10.0, -5.0, 5.0] {
            for text in try stampReadings(image, region: stamp, scale: 3, angle: angle, language: "zh-Hant") {
                let compact = text.filter { !$0.isWhitespace }
                if let found = compact.range(of: "[0-9]{2,3}(?=使字第)", options: .regularExpression) {
                    years[String(compact[found]), default: 0] += 1
                }
            }
        }

        let serial = CGRect(x: fragment.x * width - unit * 1.285, y: (1 - fragment.y) * height - unit * 0.51,
                            width: unit * 2.4, height: unit * 0.91)
        var numbers: [String: Int] = [:]
        for cutoff in [136, 140, 144, 148, 152] {
            for text in try stampReadings(image, region: serial, scale: 4, threshold: cutoff, language: "en-US") {
                var compact = text.filter { !$0.isWhitespace }
                // A slanted handwritten 1 can be read as a slash at the end of the digit crop.
                if compact.range(of: "^[0-9]{3}/$", options: .regularExpression) != nil {
                    compact = String(compact.dropLast()) + "1"
                }
                if compact.range(of: "^[0-9]{4}$", options: .regularExpression) != nil {
                    numbers[compact, default: 0] += 1
                }
            }
        }
        guard let year = years.first(where: { $0.value >= 2 }), years.values.filter({ $0 >= 2 }).count == 1,
              let number = numbers.first(where: { $0.value >= 3 }), numbers.values.filter({ $0 >= 3 }).count == 1
        else { continue }
        results.append(TextLine(text: year.key + "使字第" + number.key + "號",
                                x: prefix.x, y: prefix.y, height: prefix.height, width: prefix.width))
    }
    return results
}

func recoverInlineStamp(_ image: CGImage, observations: [VNRecognizedTextObservation], missingSuffixOnly: Bool = false) throws -> [TextLine] {
    let width = Double(image.width), height = Double(image.height)
    var references: [TextLine] = []

    func pixelRect(_ bounds: CGRect) -> CGRect {
        CGRect(x: bounds.minX * width, y: (1 - bounds.maxY) * height,
               width: bounds.width * width, height: bounds.height * height)
    }

    for observation in observations {
        guard let reading = observation.topCandidates(1).first,
              let marker = reading.string.range(of: "使字第"),
              marker.lowerBound > reading.string.startIndex,
              let yearBounds = try? reading.boundingBox(for: reading.string.startIndex..<marker.lowerBound)
        else { continue }
        let serialTail = marker.upperBound..<reading.string.endIndex
        let serialRange = reading.string.range(of: #"^\s*[0-9](?:\s*[0-9]){3}(?!\s*[0-9])"#,
                                               options: .regularExpression, range: serialTail)
            ?? reading.string.range(of: #"^\s*[^\s號号](?:\s*[^\s號号]){3}(?=\s*[號号])"#,
                                    options: .regularExpression, range: serialTail)
        guard let serialRange, let numberBounds = try? reading.boundingBox(for: serialRange) else { continue }

        let missingSuffix = reading.string[serialRange.upperBound...].trimmingCharacters(in: .whitespaces).isEmpty
        if missingSuffixOnly && !missingSuffix { continue }
        let year = pixelRect(yearBounds.boundingBox)
        let serial = pixelRect(numberBounds.boundingBox)
        let margin = (year.height * 0.05).rounded()
        var yearVariants: [(CGRect, Int, Int?)] = [(year.insetBy(dx: margin, dy: margin), 3, nil),
                                                   (year.insetBy(dx: -margin, dy: -margin), 3, 170),
                                                   (year, 3, nil)]
        if reading.string[..<marker.lowerBound].range(of: #"^\s*[0-9]{2,3}\s*$"#, options: .regularExpression) == nil {
            yearVariants += [
                (year.insetBy(dx: -year.height * 0.12, dy: -year.height * 0.15), 4, nil),
                (year.insetBy(dx: 0, dy: -year.height * 0.15), 4, 175),
                (year.insetBy(dx: 0, dy: year.height * 0.10), 4, 195),
            ]
        }
        var yearCounts: [String: Int] = [:]
        for (region, scale, cutoff) in yearVariants {
            let text = try stampReadings(image, region: scale == 3 ? region.integral : region,
                                         scale: scale, threshold: cutoff,
                                         interpolation: scale == 3 ? .default : .high, language: "en-US")
            for value in Set(text) where value.range(of: "^[0-9]{2,3}$", options: .regularExpression) != nil {
                yearCounts[value, default: 0] += 1
            }
        }

        var serialCounts: [String: Int] = [:]
        for inset in [0.0, -margin, -(serial.height * 0.13).rounded()] {
            for cutoff in [155, 160, 165] {
                let text = try stampReadings(image, region: serial.insetBy(dx: inset, dy: inset),
                                             scale: 3, threshold: cutoff, removeRule: true, language: "en-US")
                let digits = Set(text.map { $0.filter { !$0.isWhitespace && $0 != "." } })
                for value in digits where value.range(of: "^[0-9]{4}$", options: .regularExpression) != nil {
                    serialCounts[value, default: 0] += 1
                }
            }
        }
        if missingSuffix {
            // Vary the margins to separate the handwriting from the printed stamp.
            for (dx, dy) in [(0.12, 0.20), (-0.08, 0.0), (-0.08, 0.10), (-0.16, 0.10)] {
                let crop = serial.insetBy(dx: serial.height * dx, dy: serial.height * dy)
                let text = try stampReadings(image, region: crop, scale: 4, threshold: 180, language: "en-US")
                for value in Set(text.map({ $0.filter { !$0.isWhitespace && $0 != "." } }))
                    where value.range(of: "^[0-9]{4}$", options: .regularExpression) != nil {
                    serialCounts[value, default: 0] += 1
                }
            }
        }

        // Keep established readings. Retry an unresolved field around its own
        // bounds, at a scale relative to the size of the handwriting.
        let retryYear = !yearCounts.values.contains { $0 >= 2 }
        let retrySerial = !serialCounts.values.contains { $0 >= 3 }
        if retryYear {
            for (region, scale, cutoff) in yearVariants.prefix(3) {
                let pixels = region.integral
                let step = max(1, (year.height * 0.012).rounded())
                let leading = CGRect(x: pixels.minX - step, y: pixels.minY,
                                     width: pixels.width + step, height: pixels.height)
                let trailing = CGRect(x: pixels.minX, y: pixels.minY,
                                      width: pixels.width + step, height: pixels.height)
                for crop in [leading, trailing] {
                    let text = try stampReadings(image, region: crop, scale: scale, threshold: cutoff,
                                                 interpolation: .default, language: "en-US")
                    for value in Set(text) where value.range(of: "^[0-9]{2,3}$", options: .regularExpression) != nil {
                        yearCounts[value, default: 0] += 1
                    }
                }
            }
        }

        let years = yearCounts.filter { $0.value >= 2 }
        if years.count == 1 && retrySerial {
            for (dx, dy) in [(-0.10, -0.08), (-0.18, 0.06), (0.06, -0.12)] {
                let crop = serial.insetBy(dx: serial.height * dx, dy: serial.height * dy)
                for cutoff in [nil, 175] as [Int?] {
                    let text = try stampReadings(image, region: crop, scale: 4, threshold: cutoff,
                                                 removeRule: true, language: "en-US")
                    for value in Set(text.map({ $0.filter { !$0.isWhitespace && $0 != "." } }))
                        where value.range(of: "^[0-9]{4}$", options: .regularExpression) != nil {
                        serialCounts[value, default: 0] += 1
                    }
                }
            }
        }
        let serials = serialCounts.filter { $0.value >= 3 }
        if years.count == 1, serials.count == 1, let year = years.keys.first, let serial = serials.keys.first {
            let bounds = observation.boundingBox
            references.append(TextLine(text: year + "使字第" + serial + "號",
                                       x: bounds.midX, y: bounds.midY, height: bounds.height, width: bounds.width))
        }
    }
    return references
}

func recognize(_ url: URL, document: Bool, handwritten: Bool, stampHeader: Bool) throws -> [[TextLine]] {
    guard let file = CGImageSourceCreateWithURL(url as CFURL, nil),
          let pixels = CGImageSourceCreateImageAtIndex(file, 0, nil) else {
        throw CocoaError(.fileReadCorruptFile)
    }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hant", "en-US"]
    request.usesLanguageCorrection = false

    if stampHeader {
        // Isolate the header so marks elsewhere on the page do not affect
        // Vision's segmentation of the stamp. Each result still needs the
        // separate year and serial crop votes in recoverInlineStamp.
        var passes: [[TextLine]] = []
        for fraction in [0.12, 0.18, 0.25] {
            let height = (Double(pixels.height) * fraction).rounded()
            guard let header = pixels.cropping(to: CGRect(x: 0, y: 0, width: Double(pixels.width),
                                                          height: height)) else { continue }
            try VNImageRequestHandler(cgImage: header).perform([request])
            passes.append(try recoverInlineStamp(header, observations: request.results ?? []))
        }
        return passes
    }

    if document || handwritten {
        try VNImageRequestHandler(cgImage: pixels).perform([request])
        let lines = recognizedLines(request)
        if handwritten {
            return [try recoverInlineStamp(pixels, observations: request.results ?? []),
                    try recoverHandwrittenStamp(pixels, lines: lines)]
        }
        let size = CGRect(x: 0, y: 0, width: pixels.width, height: pixels.height)
        let verified = try recoverInlineStamp(pixels, observations: request.results ?? [], missingSuffixOnly: true)
        let remaining = lines.filter { line in
            !verified.contains { $0.x == line.x && $0.y == line.y }
        }
        var passes = [remaining + verified]
        for line in remaining where line.text.contains("使字") || line.text.contains("使用執照") {
            let band = CGRect(x: (line.x - 0.09) * size.width,
                              y: (1 - line.y - line.height) * size.height,
                              width: 0.38 * size.width, height: 2 * line.height * size.height)
                .intersection(size).integral
            guard band.width > 0, band.height > 0, let crop = pixels.cropping(to: band) else { continue }
            let width = crop.width * 3
            let height = crop.height * 3
            guard let canvas = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                         bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                         bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { continue }
            canvas.interpolationQuality = .high
            canvas.draw(crop, in: CGRect(x: 0, y: 0, width: width, height: height))
            guard let enlarged = canvas.makeImage() else { continue }
            try VNImageRequestHandler(cgImage: enlarged).perform([request])
            let stamp = recognizedLines(request)
            passes.append(stamp)
            for observation in request.results ?? [] {
                guard let reading = observation.topCandidates(1).first,
                      let marker = reading.string.range(of: "使"),
                      let markerBox = try? reading.boundingBox(for: marker)?.boundingBox else { continue }
                let glyph = markerBox.height * CGFloat(height) / CGFloat(width)
                let left = max(0, markerBox.minX - 1.7 * glyph)
                let region = CGRect(x: left * CGFloat(width),
                                    y: (1 - markerBox.maxY - 0.06) * CGFloat(height),
                                    width: (markerBox.minX - left) * CGFloat(width),
                                    height: (markerBox.height + 0.12) * CGFloat(height)).integral
                guard region.width > 0, let yearCrop = enlarged.cropping(to: region) else { continue }
                let digits = VNRecognizeTextRequest()
                digits.recognitionLevel = .accurate
                digits.recognitionLanguages = ["en-US"]
                digits.usesLanguageCorrection = false
                try VNImageRequestHandler(cgImage: yearCrop).perform([digits])
                let readings = recognizedLines(digits)
                let serial = stamp
                    .filter { $0.x > observation.boundingBox.midX &&
                        abs($0.y - markerBox.midY) <= max($0.height, markerBox.height) * 0.5 &&
                        $0.text.range(of: "^[0-9]{1,4} *號?$", options: .regularExpression) != nil }
                    .min { $0.x < $1.x }
                if let year = readings.first?.text,
                   year.range(of: "^[0-9]{2,3}$", options: .regularExpression) != nil,
                   let serial {
                    let reference = TextLine(text: year + "使字第" + serial.text,
                                             x: left, y: markerBox.midY, height: markerBox.height, width: markerBox.width)
                    passes.append([reference])
                }
            }
        }
        return passes
    }

    // Map labels are often diagonal. Rotate and enlarge them before recognition.
    return try [0, -30, -40, -50, 30, 40, 50].map { angle in
        let rotation = Double(angle) * .pi / 180
        let input = CGRect(x: 0, y: 0, width: pixels.width, height: pixels.height)
        let bounds = input.applying(CGAffineTransform(rotationAngle: rotation)).integral
        guard let canvas = CGContext(
            data: nil, width: Int(bounds.width) * 2, height: Int(bounds.height) * 2,
            bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        ) else { throw CocoaError(.fileReadCorruptFile) }
        canvas.scaleBy(x: 2, y: 2)
        canvas.translateBy(x: -bounds.minX, y: -bounds.minY)
        canvas.rotate(by: rotation)
        canvas.draw(pixels, in: input)
        guard let bitmap = canvas.makeImage() else { throw CocoaError(.fileReadCorruptFile) }
        try VNImageRequestHandler(cgImage: bitmap).perform([request])
        return recognizedLines(request)
    }
}

func recognizedLines(_ request: VNRecognizeTextRequest) -> [TextLine] {
    return (request.results ?? []).compactMap { result in
        guard let candidate = result.topCandidates(1).first else { return nil }
        let bounds = result.boundingBox
        return TextLine(text: candidate.string, x: bounds.midX, y: bounds.midY, height: bounds.height, width: bounds.width)
    }
}

do {
    guard (2...3).contains(CommandLine.arguments.count) else {
        FileHandle.standardError.write(Data("Usage: swift permit_vision.swift IMAGE [--document | --handwritten | --stamp-header]\n".utf8))
        exit(2)
    }
    let url = URL(fileURLWithPath: CommandLine.arguments[1])
    let mode = CommandLine.arguments.dropFirst(2).first
    let data = try JSONEncoder().encode(recognize(url, document: mode == "--document",
                                                 handwritten: mode == "--handwritten", stampHeader: mode == "--stamp-header"))
    FileHandle.standardOutput.write(data)
} catch {
    FileHandle.standardError.write(Data("OCR failed: \(error.localizedDescription)\n".utf8))
    exit(1)
}
