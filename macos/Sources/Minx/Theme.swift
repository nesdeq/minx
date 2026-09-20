import AppKit
import SwiftUI

/// The sizes chosen for the window; every other view sizes itself.
enum Layout {
    static let windowWidth = 760.0
    static let windowHeight = 820.0
    static let columnWidth = 720.0
    static let sidebarWidth = 380.0
    static let composerLines = 6  // past this the input scrolls instead of growing
    static let imageHeight = 420.0
    static let rowSpacing = 12.0
    static let dialogWidth = 680.0
    static let dialogHeight = 620.0

    /// How much of the screen's height a fresh window may take before it reads as a takeover.
    static let windowShare = 0.7

    /// The window minx asks for the first time, sized to leave the screen room.
    static var window: CGSize {
        let visible = NSScreen.main?.visibleFrame.size
            ?? CGSize(width: windowWidth, height: windowHeight)
        return CGSize(width: min(windowWidth, visible.width),
                      height: min(windowHeight, visible.height * windowShare))
    }
}

/// GNOME Console's font scale range and step, as minx already uses for the GTK window.
enum Zoom {
    static let minimum = 0.5
    static let maximum = 4.0
    static let step = 0.1

    static func snap(_ scale: Double) -> Double {
        min(maximum, max(minimum, (scale / step).rounded() * step))
    }
}

/// Raleway at the size the system's own text styles report, times the window's
/// zoom: the display settings decide the base and ⌘± moves it from there. Code
/// and command output keep a monospaced face, where columns have to line up.
struct Fonts {
    /// Bundled in the app (Fonts/, OFL-1.1), so the window reads the same on any Mac.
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

    /// The system's size for a text style at this zoom; AppKit reports what the
    /// display settings say, so nothing here is a hardcoded point size.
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
