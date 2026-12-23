// audiocap — capture macOS system audio via ScreenCaptureKit to a 16 kHz mono WAV.
// Usage: audiocap /path/to/out.wav
// Stops cleanly on SIGINT/SIGTERM (rewrites the WAV header sizes before exit).
// The WAV header is also patched periodically so a hard kill still leaves a
// playable file.

import AVFoundation
import CoreMedia
import Foundation
import ScreenCaptureKit

let SAMPLE_RATE = 16000

guard CommandLine.arguments.count >= 2 else {
    FileHandle.standardError.write("usage: audiocap out.wav\n".data(using: .utf8)!)
    exit(2)
}
let outPath = CommandLine.arguments[1]

final class WavWriter {
    let handle: FileHandle
    var dataBytes: UInt32 = 0
    private var sinceHeaderPatch = 0

    init?(path: String) {
        FileManager.default.createFile(atPath: path, contents: nil)
        guard let h = FileHandle(forWritingAtPath: path) else { return nil }
        handle = h
        handle.write(Self.header(dataBytes: 0))
    }

    static func header(dataBytes: UInt32) -> Data {
        var d = Data()
        func put(_ s: String) { d.append(s.data(using: .ascii)!) }
        func put32(_ v: UInt32) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 4)) }
        func put16(_ v: UInt16) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 2)) }
        put("RIFF"); put32(36 + dataBytes); put("WAVE")
        put("fmt "); put32(16); put16(1); put16(1)
        put32(UInt32(SAMPLE_RATE)); put32(UInt32(SAMPLE_RATE * 2)); put16(2); put16(16)
        put("data"); put32(dataBytes)
        return d
    }

    func append(_ samples: [Int16]) {
        samples.withUnsafeBufferPointer { buf in
            handle.write(Data(buffer: buf))
        }
        dataBytes += UInt32(samples.count * 2)
        sinceHeaderPatch += samples.count
        // patch sizes every ~5 s so a hard kill still leaves a valid file
        if sinceHeaderPatch >= SAMPLE_RATE * 5 {
            sinceHeaderPatch = 0
            patchHeader()
        }
    }

    func patchHeader() {
        let pos = handle.offsetInFile
        handle.seek(toFileOffset: 0)
        handle.write(Self.header(dataBytes: dataBytes))
        handle.seek(toFileOffset: pos)
    }

    func close() {
        patchHeader()
        handle.closeFile()
    }
}

final class AudioSink: NSObject, SCStreamOutput, SCStreamDelegate {
    let writer: WavWriter
    init(writer: WavWriter) { self.writer = writer }

    func stream(_ stream: SCStream, didOutputSampleBuffer sbuf: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sbuf.isValid else { return }
        guard let block = CMSampleBufferGetDataBuffer(sbuf) else { return }
        let length = CMBlockBufferGetDataLength(block)
        guard length > 0 else { return }
        var raw = [Float32](repeating: 0, count: length / 4)
        raw.withUnsafeMutableBytes { dst in
            _ = CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: length, destination: dst.baseAddress!)
        }
        let pcm = raw.map { Int16(max(-32768, min(32767, Int($0 * 32767)))) }
        writer.append(pcm)
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        FileHandle.standardError.write("stream stopped: \(error)\n".data(using: .utf8)!)
        writer.close()
        exit(3)
    }
}

guard let writer = WavWriter(path: outPath) else {
    FileHandle.standardError.write("cannot open \(outPath)\n".data(using: .utf8)!)
    exit(2)
}

var theStream: SCStream?

func shutdown() {
    let sem = DispatchSemaphore(value: 0)
    if let s = theStream {
        s.stopCapture { _ in sem.signal() }
        _ = sem.wait(timeout: .now() + 3)
    }
    writer.close()
    exit(0)
}

for sig in [SIGINT, SIGTERM] {
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    src.setEventHandler { shutdown() }
    src.resume()
    // keep sources alive
    _ = Unmanaged.passRetained(src)
}

SCShareableContent.getWithCompletionHandler { content, error in
    guard let content = content, let display = content.displays.first else {
        FileHandle.standardError.write("no shareable content: \(String(describing: error))\n".data(using: .utf8)!)
        exit(4)
    }
    let filter = SCContentFilter(display: display, excludingWindows: [])
    let cfg = SCStreamConfiguration()
    cfg.capturesAudio = true
    cfg.excludesCurrentProcessAudio = true
    cfg.sampleRate = SAMPLE_RATE
    cfg.channelCount = 1
    cfg.width = 2
    cfg.height = 2
    cfg.minimumFrameInterval = CMTime(value: 1, timescale: 1)

    let sink = AudioSink(writer: writer)
    let stream = SCStream(filter: filter, configuration: cfg, delegate: sink)
    theStream = stream
    // retain sink for the stream's lifetime
    _ = Unmanaged.passRetained(sink)
    do {
        try stream.addStreamOutput(sink, type: .audio, sampleHandlerQueue: DispatchQueue(label: "notula.audiocap"))
    } catch {
        FileHandle.standardError.write("addStreamOutput failed: \(error)\n".data(using: .utf8)!)
        exit(4)
    }
    stream.startCapture { err in
        if let err = err {
            FileHandle.standardError.write("start failed: \(err)\n".data(using: .utf8)!)
            exit(4)
        }
        print("recording")
        fflush(stdout)
    }
}

RunLoop.main.run()
