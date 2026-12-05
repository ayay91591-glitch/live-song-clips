import Foundation
import CryptoKit

let keyOffsets = [0, 7, 20, 33, 40, 47, 59, 66, 76, 89, 99, 127]
let input = FileHandle.standardInput.readDataToEndOfFile()
func decode(_ input: Data) throws -> Data {
    var encoded = Array(input.filter { ![9, 10, 13, 32].contains($0) })
    if encoded.first == 123 { return input }
    guard encoded.count >= 131 else { throw CocoaError(.fileReadCorruptFile) }
    var keyParts = [UInt8]()
    for offset in keyOffsets.reversed() {
        keyParts.insert(contentsOf: encoded[offset..<offset + 4], at: 0)
        encoded.removeSubrange(offset..<offset + 4)
    }
    guard let body = Data(base64Encoded: Data(encoded)), body.count >= 16 else {
        throw CocoaError(.fileReadCorruptFile)
    }
    let key = SymmetricKey(data: keyParts.prefix(32))
    let nonce = try AES.GCM.Nonce(data: keyParts.suffix(16))
    return try AES.GCM.open(AES.GCM.SealedBox(nonce: nonce, ciphertext: body.dropLast(16), tag: body.suffix(16)), using: key)
}
func encode(_ input: Data) throws -> Data {
    let alphabet = Array("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ".utf8)
    let secret = (0..<48).map { _ in alphabet.randomElement()! }
    let key = SymmetricKey(data: secret.prefix(32))
    let nonce = try AES.GCM.Nonce(data: secret.suffix(16))
    let box = try AES.GCM.seal(input, using: key, nonce: nonce)
    var encoded = Array((box.ciphertext + box.tag).base64EncodedData())
    for (index, offset) in keyOffsets.enumerated() {
        encoded.insert(contentsOf: secret[index * 4 ..< index * 4 + 4], at: offset)
    }
    return Data(encoded)
}
do {
    let output = try CommandLine.arguments.dropFirst().first == "encode" ? encode(input) : decode(input)
    FileHandle.standardOutput.write(output)
} catch {
    FileHandle.standardError.write(Data("无法读写剪映草稿格式：\(error)\n".utf8))
    exit(1)
}
