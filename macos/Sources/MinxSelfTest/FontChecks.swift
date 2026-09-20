import AppKit
import CoreText
import Foundation

/// The bundled face. `Font.custom` falls back to the system font without a word,
/// so a family that stopped resolving would show as nothing but a different look.
func fontChecks(_ t: Tester) {
    let fonts = URL(fileURLWithPath: #filePath)  // Sources/MinxSelfTest/FontChecks.swift
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .appendingPathComponent("Fonts")

    t.test("the shipped family registers and carries its weights") {
        let files = (try? FileManager.default.contentsOfDirectory(atPath: fonts.path)) ?? []
        let faces = files.filter { $0.hasSuffix(".ttf") }
        t.isTrue(faces.count == 2, "roman and italic are shipped: \(faces)")
        t.isTrue(files.contains("OFL.txt"), "the licence travels with them: \(files)")
        for face in faces {
            var failure: Unmanaged<CFError>?
            let url = fonts.appendingPathComponent(face) as CFURL
            t.isTrue(CTFontManagerRegisterFontsForURL(url, .process, &failure), "registers \(face)")
        }
        guard let regular = NSFont(name: "Raleway", size: 13) else {
            return t.fail("Raleway does not resolve by family name")
        }
        t.isTrue(regular.fontName.hasPrefix("Raleway"), regular.fontName)
        let bold = NSFontManager.shared.convert(regular, toHaveTrait: .boldFontMask)
        t.isTrue(bold.fontName.lowercased().contains("bold"), "a bold face: \(bold.fontName)")
    }
}
