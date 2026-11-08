import AppKit
import SwiftUI

/// The sizes chosen for the window and its dialogs and sheets.
enum Layout {
    static let windowWidth = 760.0
    static let windowHeight = 820.0
    static let minimumWidth = 520.0
    static let minimumHeight = 400.0
    static let columnWidth = 720.0
    static let sidebarWidth = 380.0
    static let composerLines = 6  // past this the input scrolls instead of growing
    static let imageHeight = 420.0
    static let rowSpacing = 12.0
    static let dialogWidth = 680.0
    static let dialogHeight = 620.0
    static let keySheetWidth = 460.0
    static let saveSheetWidth = 420.0
    static let smallDialogWidth = 360.0  // the shortcuts and about dialogs

    /// The share of the screen's height a fresh window takes.
    static let windowShare = 0.7

    /// The window minx asks for the first time, sized to leave the screen room.
    static var window: CGSize {
        let visible = NSScreen.main?.visibleFrame.size
            ?? CGSize(width: windowWidth, height: windowHeight)
        return CGSize(width: min(windowWidth, visible.width),
                      height: min(windowHeight, visible.height * windowShare))
    }
}

/// The text zoom range and step, and snapping to it.
enum Zoom {
    static let minimum = 0.5
    static let maximum = 4.0
    static let step = 0.1

    static func snap(_ scale: Double) -> Double {
        min(maximum, max(minimum, (scale / step).rounded() * step))
    }
}

/// Raleway at the size the system's text styles report, times the window's zoom.
struct Fonts {
    /// Bundled with the app, so the window reads the same on any Mac.
    static let family = "Raleway"

    var scale = 1.0

    var body: Font { prose(.body) }
    var emphasis: Font { prose(.body).weight(.semibold) }
    var caption: Font { prose(.caption1) }
    var mono: Font { .system(size: points(.callout), design: .monospaced) }
    var smallMono: Font { .system(size: points(.caption1), design: .monospaced) }

    func heading(_ level: Int) -> Font {
        switch level {
        case 1: return prose(.title1).weight(.bold)
        case 2: return prose(.title2).weight(.bold)
        case 3: return prose(.title3).weight(.semibold)
        default: return prose(.headline).weight(.semibold)
        }
    }

    func prose(_ style: NSFont.TextStyle) -> Font {
        .custom(Self.family, fixedSize: points(style))
    }

    /// The system's size for a text style, at this zoom.
    func points(_ style: NSFont.TextStyle) -> Double {
        NSFont.preferredFont(forTextStyle: style).pointSize * scale
    }

    /// One line of body text, and the height of the controls that sit beside it.
    var line: Double {
        let size = points(.body)
        let font = NSFont(name: Self.family, size: size) ?? .systemFont(ofSize: size)
        return (font.ascender - font.descender + font.leading).rounded(.up)
    }

    var control: Double { line + 12 }
}

private struct FontsKey: EnvironmentKey {
    static let defaultValue = Fonts()
}

extension EnvironmentValues {
    var fonts: Fonts {
        get { self[FontsKey.self] }
        set { self[FontsKey.self] = newValue }
    }
}
