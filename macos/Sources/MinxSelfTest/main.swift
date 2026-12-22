import Foundation

let tester = Tester()
termTextChecks(tester)
carryChecks(tester)
markdownChecks(tester)
memoryChecks(tester)
protocolChecks(tester)
refusalChecks(tester)
latestChecks(tester)
quietLinesChecks(tester)
inputWalkChecks(tester)
transcriptChecks(tester)
fontChecks(tester)

// the spawn check needs an installed minx, so it runs only when one is named
let named = CommandLine.arguments.dropFirst().first
    ?? ProcessInfo.processInfo.environment["MINX_PYTHON"] ?? ""
if named.isEmpty {
    print("(no interpreter named, so the spawn checks were skipped)")
} else {
    spawnChecks(tester, python: named)
}
exit(tester.report())
