import CryptoKit
import Darwin
import Foundation

// Restore the dates of an existing archive without opening any media for writing.
private enum Failure: Error {
  case arguments, volume, invalidCatalog, busy, changed, noDate, stopped
}
private func check(_ value: Bool, _ e: Failure = .invalidCatalog) throws { if !value { throw e } }
private func sha(_ data: Data) -> String {
  SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
}
private struct Entry: Codable {
  let file: String
  let size: Int64
  let inode: UInt64
  let before: FileTimes
  let target: Int
}
private struct Item: Decodable {
  struct File: Decodable {
    let file: String
    let bytes: Int64
  }
  let created: String
  let files: [File]
}
private struct Summary: Decodable {
  let assetsSHA256, manifestSHA256, albumsSHA256: String
  let counts: [String: Int]
}
private func run() throws {
  let args = CommandLine.arguments
  try check(
    args.count == 4 && ["--plan", "--apply", "--verify", "--rollback"].contains(args[1]), .arguments
  )
  let action = args[1]
  let dir = URL(fileURLWithPath: args[2], isDirectory: true).standardizedFileURL
  let parent = dir.deletingLastPathComponent()
  let root = parent.deletingLastPathComponent()
  try check(
    parent.lastPathComponent == "Metadata" && dir.path.hasPrefix("/Volumes/")
      && dir.resolvingSymlinksInPath().path == dir.path, .arguments)
  let vol = URL(fileURLWithPath: "/Volumes/" + dir.pathComponents[2], isDirectory: true)
  let fm = FileManager.default
  let expected = UUID(uuidString: args[3])
  func guardVolume() throws {
    let values = try URL(fileURLWithPath: vol.path).resourceValues(forKeys: [
      .volumeUUIDStringKey, .volumeIsLocalKey, .volumeIsInternalKey, .volumeIsEncryptedKey,
    ])
    try check(
      expected != nil && values.volumeUUIDString?.uppercased() == expected?.uuidString
        && values.volumeIsInternal == false && values.volumeIsEncrypted == true
        && values.volumeIsLocal == true, .volume)
    try check(!fm.fileExists(atPath: root.appendingPathComponent("STOP").path), .stopped)
  }
  try guardVolume()
  func read(_ url: URL) throws -> Data {
    try check(url.resolvingSymlinksInPath().path == url.path)
    return try Data(contentsOf: url)
  }
  let manifest = root.appendingPathComponent("manifest.jsonl")
  let lock = try FileHandle(forReadingFrom: manifest)
  defer { try? lock.close() }
  try check(flock(lock.fileDescriptor, LOCK_EX | LOCK_NB) == 0, .busy)
  let dev = try inspectFile(lock.fileDescriptor).st_dev
  let summary = try JSONDecoder().decode(
    Summary.self, from: read(dir.appendingPathComponent("summary.json")))
  try check(try sha(read(manifest)) == summary.manifestSHA256)
  try check(try sha(read(dir.appendingPathComponent("albums.json"))) == summary.albumsSHA256)
  let raw = try read(dir.appendingPathComponent("assets.jsonl"))
  try check(sha(raw) == summary.assetsSHA256)
  for d in ["Originals", "Live Photo Recovery"] {
    let loc = root.appendingPathComponent(d)
    if fm.fileExists(atPath: loc.path) { try check(loc.resolvingSymlinksInPath().path == loc.path) }
  }
  let decoder = JSONDecoder()
  let encoder = JSONEncoder()
  encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
  let formatter = ISO8601DateFormatter()
  let fileRE = try NSRegularExpression(
    pattern:
      #"^(Originals/[0-9]{4,8}-[0-9]{2}|Live Photo Recovery/[a-f0-9]{64}-(still|motion))\.[A-Za-z0-9]{1,12}$"#
  )
  var targets = [String: (Int, Int64)]()
  var items = 0
  for line in raw.split(separator: 10) {
    let item = try decoder.decode(Item.self, from: line)
    guard let date = formatter.date(from: item.created) else { throw Failure.noDate }
    items += 1
    for part in item.files {
      let name = part.file
      let range = NSRange(name.startIndex..., in: name)
      try check(
        fileRE.firstMatch(in: name, range: range)?.range == range && targets[name] == nil
          && part.bytes > 0)
      targets[name] = (Int(date.timeIntervalSince1970.rounded(.down)), part.bytes)
    }
  }
  try check(
    summary.counts["files"] == targets.count && summary.counts["items"] == items && items > 0)
  let journal = dir.appendingPathComponent("timestamps-before.jsonl")
  let proof = dir.appendingPathComponent("timestamps-before.sha256")
  let planning = action == "--plan"
  var backup = Data()
  var entries = [Entry]()
  if planning {
    try check(!fm.fileExists(atPath: journal.path) && !fm.fileExists(atPath: proof.path))
  } else {
    let old = try read(journal)
    try check(try read(proof) == Data((sha(old) + "\n").utf8))
    var seen = Set<String>()
    for line in old.split(separator: 10) {
      let e = try decoder.decode(Entry.self, from: line)
      try check(
        seen.insert(e.file).inserted && targets[e.file]?.0 == e.target
          && targets[e.file]?.1 == e.size)
      entries.append(e)
    }
    try check(seen.count == targets.count)
  }
  var changed = 0
  let files = planning ? targets.keys.sorted() : entries.map { $0.file }
  print("mode", action, "files", files.count)
  fflush(stdout)
  for (i, file) in files.enumerated() {
    if i % 1000 == 0 { try guardVolume() }
    if i > 0 && i % 20000 == 0 {
      print("checked", i, "changed", changed)
      fflush(stdout)
    }
    try autoreleasepool {
      let path = root.appendingPathComponent(file)
      let fd = open(path.path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)
      guard fd >= 0 else { throw Failure.changed }
      defer { close(fd) }
      let info = try inspectFile(fd)
      guard let (sec, size) = targets[file] else { throw Failure.invalidCatalog }
      try check(info.st_dev == dev && info.st_size == size, .changed)
      let current = FileTimes(info)
      let target = FileTimes(seconds: sec)
      if planning {
        let row = Entry(
          file: file, size: size, inode: UInt64(info.st_ino), before: current, target: sec)
        backup.append(try encoder.encode(row))
        backup.append(10)
        return
      }
      let row = entries[i]
      try check(
        row.inode == UInt64(info.st_ino) && (current == row.before || current == target), .changed)
      if action == "--verify" {
        try check(current == target, .changed)
        return
      }
      let requested = action == "--rollback" ? row.before : target
      if current != requested {
        try setTimes(fd, requested)
        changed += 1
      }
    }
  }
  try guardVolume()
  if planning {
    try backup.write(to: journal, options: .withoutOverwriting)
    let h = try FileHandle(forWritingTo: journal)
    try h.synchronize()
    try h.close()
    try check(try read(journal) == backup)
    try Data((sha(backup) + "\n").utf8).write(to: proof, options: .withoutOverwriting)
  }
  print("success", action, "checked", files.count, "changed", changed)
}
@main struct RestoreDates {
  static func main() {
    do { try run() } catch {
      if let f = error as? Failure {
        print("stopped", f)
      } else if let e = error as? TimestampError {
        print("stopped", e)
      } else {
        print("stopped", type(of: error), (error as NSError).code)
      }
      exit(1)
    }
  }
}
