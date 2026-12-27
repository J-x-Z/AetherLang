// A disposable Security.framework operation and an independent CryptoKit
// peer. No persistent items, keychain query, UI or private key export.
import Foundation
import Security
import CryptoKit

enum Failure: Error {
    case invalid
}

func require(_ ok: Bool) throws {
    if !ok { throw Failure.invalid }
}
func file(_ s: String) -> URL { URL(fileURLWithPath: s) }
func exercise() throws {
    let message = try Data(contentsOf: file("message"))
    let wrong = try Data(contentsOf: file("wrong"))
    let opts: [CFString: Any] = [
        kSecAttrKeyType: kSecAttrKeyTypeECSECPrimeRandom,
        kSecAttrKeySizeInBits: 256,
        kSecPrivateKeyAttrs: [kSecAttrIsPermanent: false],
        kSecPublicKeyAttrs: [kSecAttrIsPermanent: false]
    ]
    let algorithm = SecKeyAlgorithm.ecdsaSignatureMessageX962SHA256
    guard let key = SecKeyCreateRandomKey(opts as CFDictionary, nil),
          let pub = SecKeyCopyPublicKey(key),
          let sig = SecKeyCreateSignature(key, algorithm, message as CFData, nil) else {
        throw Failure.invalid
    }
    try require(SecKeyVerifySignature(pub, algorithm, message as CFData, sig, nil))
    try require(!SecKeyVerifySignature(pub, algorithm, wrong as CFData, sig, nil))

    let local = Curve25519.Signing.PrivateKey()
    let signed = try local.signature(for: message)
    // RFC 8410 SubjectPublicKeyInfo, Ed25519, parameters absent.
    let prefix = Data([0x30,0x2a,0x30,0x05,0x06,0x03,0x2b,0x65,0x70,0x03,0x21,0x00])
    let own = prefix + local.publicKey.rawRepresentation
    try own.write(to: file("apple.pub"))
    try signed.write(to: file("apple.sig"))

    let spki = try Data(contentsOf: file("aether.pub"))
    try require(spki.count == prefix.count + 32 && spki.starts(with: prefix))
    let peer = try Curve25519.Signing.PublicKey(rawRepresentation: spki.dropFirst(prefix.count))
    let peerSig = try Data(contentsOf: file("aether.sig"))
    try require(peer.isValidSignature(peerSig, for: message))
    try require(!peer.isValidSignature(peerSig, for: wrong))
}

do {
    try exercise()
} catch {
    exit(1)
}
