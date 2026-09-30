import Foundation

/// How many leading bytes of a chunk are whole UTF-8; the rest begin a character the next read completes.
public func wholeUTF8Prefix(_ bytes: [UInt8]) -> Int {
    // a character is at most four bytes, so its lead byte is at most four back from the end
    var index = bytes.count - 1
    while index >= max(0, bytes.count - 4) {
        let byte = bytes[index]
        if byte & 0xC0 != 0x80 {
            let length = byte < 0x80 ? 1 : byte >= 0xF8 ? 1 : byte >= 0xF0 ? 4 : byte >= 0xE0 ? 3 : byte >= 0xC0 ? 2 : 1
            return bytes.count - index < length ? index : bytes.count
        }
        index -= 1
    }
    return bytes.count  // no lead byte in reach: stray continuation bytes, which the decoder marks
}
