import SwiftUI

/// One piece of view state.
///
/// SwiftUI's `@State` is a macro in this SDK and its plugin ships with Xcode
/// alone, while minx installs with the Command Line Tools; an observable object
/// is the same thing with a name, and `$local.value` is still a binding.
@MainActor
final class Local<Value>: ObservableObject {
    @Published var value: Value

    init(_ value: Value) {
        self.value = value
    }
}
