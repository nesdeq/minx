import SwiftUI

/// One piece of view state; `@State` is a macro whose plugin ships only with Xcode.
@MainActor
final class Local<Value>: ObservableObject {
    @Published var value: Value

    init(_ value: Value) {
        self.value = value
    }
}
