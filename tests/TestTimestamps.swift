import Foundation

@main struct TestTimestamps {
  static func main() throws {
    let file = URL(fileURLWithPath: CommandLine.arguments[1]).appendingPathComponent(
      ".date-test-" + UUID().uuidString)
    let bytes = Data("Timestamp verification".utf8)
    try bytes.write(to: file, options: .withoutOverwriting)
    defer { try? FileManager.default.removeItem(at: file) }
    let fd = open(file.path, O_RDONLY | O_NOFOLLOW)
    precondition(fd >= 0)
    defer { close(fd) }
    let before = try FileTimes(inspectFile(fd))
    try setCaptureTime(file, nil)
    let unchanged = try FileTimes(inspectFile(fd))
    precondition(before == unchanged)
    // Fixed UTC year boundaries before, at and after the Unix epoch.
    for sec in [946_684_800, 0, -315_619_200] {
      try setCaptureTime(file, Date(timeIntervalSince1970: Double(sec)))
      let actual = try FileTimes(inspectFile(fd))
      precondition(actual == FileTimes(seconds: sec))
    }
    try setTimes(fd, before)
    let data = try Data(contentsOf: file)
    precondition(data == bytes)
    print("Creation date, modification date, rollback, and content checks passed")
  }
}
