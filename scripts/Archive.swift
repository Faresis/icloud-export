import CryptoKit
import Foundation
import Photos
import UniformTypeIdentifiers

// The archive is the source of truth. Rebuild the lookup table from checked rows.
struct Part: Codable {
  let file, originalName, contentType, sha256: String
  let bytes: Int64
  let type: Int
}
struct Record: Codable {
  let index: Int
  let id, kind, created: String
  let live: Bool
  let files: [Part]
  let errors: [String]
}
struct Selection: Codable {
  let volume: UUID
  let start: Int
  let target: Int
  let ids: [String]
}
func require(_ ok: Bool, _ code: String) throws {
  if !ok { throw Issue(code) }
}
func regular(_ url: URL, directory: Bool = false) throws {
  let a = try fm.attributesOfItem(atPath: url.path)
  try require(
    a[.type] as? FileAttributeType == (directory ? .typeDirectory : .typeRegular),
    "unexpected-file-type")
  try require(url.resolvingSymlinksInPath().path == url.path, "unsafe-path")
  let v = try url.resourceValues(forKeys: [.volumeUUIDStringKey])
  try require(v.volumeUUIDString?.uppercased() == expectedVolume.uuidString, "different-device")
}
func originalParts(_ asset: PHAsset) -> [PHAssetResource] {
  PHAssetResource.assetResources(for: asset).filter {
    [.photo, .alternatePhoto, .video, .pairedVideo, .audio].contains($0.type)
  }
}
func matches(_ part: Part, _ r: PHAssetResource) -> Bool {
  guard part.type == r.type.rawValue, part.contentType == r.contentType.identifier else {
    return false
  }
  if let size = r.dataSize, size > 0 { return Int64(size) == part.bytes }
  // PhotoKit can omit a size for a remote original. Require the recorded name as well.
  return !part.originalName.isEmpty && part.originalName == r.filename
}
func checkLocal(_ part: Part, in directory: URL) throws {
  try require(
    part.file.range(
      of: #"^Originals/[0-9]{4,8}-[0-9]{2}\.[A-Za-z0-9]{1,12}$"#, options: .regularExpression)
      != nil,
    "invalid-file-path")
  let url = directory.appendingPathComponent(part.file)
  try regular(url)
  let size = try url.resourceValues(forKeys: [.fileSizeKey]).fileSize
  try require(part.bytes > 0 && Int64(size ?? -1) == part.bytes, "archived-size")
  let checksum = try verify(url)
  try require(checksum == part.sha256, "archived-digest")
}
func checkLive(_ row: Record, _ asset: PHAsset) throws {
  try require(
    row.kind == (asset.mediaType == .video ? "video" : "photo")
      && row.live == asset.mediaSubtypes.contains(.photoLive), "kind-changed")
  var parts = originalParts(asset)
  try require(parts.count == row.files.count, "components-changed")
  for file in row.files {
    let choices = parts.indices.filter { matches(file, parts[$0]) }
    guard choices.count == 1 else { throw Issue("ambiguous-or-changed-original") }
    if (parts[choices[0]].dataSize ?? 0) == 0 { unknownSizes += 1 }
    parts.remove(at: choices[0])
  }
}
func auditArchive(_ dir: URL, into index: inout [String: Record], selection: Selection? = nil)
  throws
  -> Int
{
  let log = dir.appendingPathComponent("manifest.jsonl")
  let media = dir.appendingPathComponent("Originals")
  try regular(dir, directory: true)
  try regular(log)
  try regular(media, directory: true)
  let data = try Data(contentsOf: log)
  try require(data.isEmpty || data.last == 10, "partial-row")
  var names = Set<String>()
  var n = 0
  for line in data.split(separator: 10) {
    try autoreleasepool {
      let row = try JSONDecoder().decode(Record.self, from: line)
      n += 1
      try require(
        row.index == n && !row.id.isEmpty && index[row.id] == nil && row.errors.isEmpty,
        "record-conflict")
      if let plan = selection, n > plan.start {
        try require(n <= plan.target && row.id == plan.ids[n - plan.start - 1], "plan-conflict")
      }
      let types = Set(row.files.map { $0.type })
      try require(
        types.contains(row.kind == "photo" ? 1 : 2) && (!row.live || types.contains(9)),
        "incomplete-record")
      for file in row.files {
        try require(names.insert(file.file).inserted, "duplicate-path")
        try checkLocal(file, in: dir)
      }
      index[row.id] = row
    }
  }
  let contents = try fm.contentsOfDirectory(atPath: media.path)
  for name in contents where name != ".DS_Store" && !names.contains("Originals/" + name) {
    // Only a verified receipt from the next unfinished record can claim this file.
    let receipt = dir.appendingPathComponent(".pending/\(name).json")
    try require(
      selection != nil && name.hasPrefix(String(format: "%04d-", n + 1))
        && fm.fileExists(atPath: receipt.path), "untracked-file")
  }
  return n
}
func readPlan(_ dir: URL, start: Int, target: Int) throws -> Selection {
  let url = dir.appendingPathComponent(".pending/selection.json")
  try regular(url)
  let plan = try JSONDecoder().decode(Selection.self, from: Data(contentsOf: url))
  try require(
    plan.start == start && plan.target == target && plan.volume == expectedVolume
      && plan.ids.count == target - start && plan.ids.count <= 1000
      && Set(plan.ids).count == plan.ids.count, "plan-invalid")
  return plan
}
func addResource(_ r: PHAssetResource, _ n: Int, _ j: Int) throws -> [String: Any] {
  let file = outputName(r, n, j)
  let final = originals.appendingPathComponent(file)
  let receipt = folder.appendingPathComponent(".pending/\(file).json")
  if fm.fileExists(atPath: receipt.path) {
    try regular(receipt)
    let data = try Data(contentsOf: receipt)
    let info = try JSONDecoder().decode(Part.self, from: data)
    try require(info.file == "Originals/" + file && matches(info, r), "pending-mismatch")
    guard var result = try JSONSerialization.jsonObject(with: data) as? [String: Any],
      result["assetID"] as? String == r.assetLocalIdentifier
    else { throw Issue("receipt-identity") }
    if !fm.fileExists(atPath: final.path) {
      guard let temp = result["temp"] as? String, temp.hasPrefix(".partial-"),
        UUID(uuidString: String(temp.dropFirst(9))) != nil
      else { throw Issue("invalid-stage") }
      let stage = folder.appendingPathComponent(".pending/" + temp)
      try regular(stage)
      let checksum = try verify(stage)
      try require(checksum == info.sha256, "pending-corrupt")
      try fm.moveItem(at: stage, to: final)
    }
    try checkLocal(info, in: folder)
    result.removeValue(forKey: "assetID")
    result.removeValue(forKey: "temp")
    files += 1
    bytes += info.bytes
    return result
  }
  try require(!fm.fileExists(atPath: final.path), "would-overwrite")
  for attempt in 0...2 {
    do { return try save(r, n, j) } catch {
      if attempt == 2 || fm.fileExists(atPath: receipt.path) { throw error }
      retried += 1
      report("retry", message(error))
      Thread.sleep(forTimeInterval: Double(2 + attempt * 4))
      try checkDrive()
    }
  }
  throw Issue("transfer-failed")
}
func extendArchive(_ opts: PHFetchOptions) throws {
  try regular(root, directory: true)
  let seed = root.appendingPathComponent("manifest.jsonl")
  try regular(seed)
  let lock = try FileHandle(forReadingFrom: seed)
  defer { try? lock.close() }
  try require(flock(lock.fileDescriptor, LOCK_EX | LOCK_NB) == 0, "archive-busy")
  report("checking-files")
  var index = [String: Record]()
  let pending = root.appendingPathComponent(".pending", isDirectory: true)
  let selectionURL = pending.appendingPathComponent("selection.json")
  var current: Selection?
  if fm.fileExists(atPath: pending.path) {
    try regular(pending, directory: true)
    if fm.fileExists(atPath: selectionURL.path) {
      current = try readPlan(root, start: seedCount, target: limit)
    }
  }
  let count = try auditArchive(root, into: &index, selection: current)
  try require(
    count >= seedCount && count <= limit
      && (current != nil || count == seedCount || count == limit), "baseline-count")
  let done = count - seedCount
  let originalLength = try lock.seekToEnd()
  let missing = limit - index.count
  try require((0...1000).contains(missing), "invalid-batch-size")
  report("matching-library")
  let all = PHAsset.fetchAssets(with: opts)
  var fresh = [String]()
  var wanted = Set(current.map { Array($0.ids.dropFirst(done)) } ?? [])
  var selected = [String: PHAsset]()
  var seen = Set<String>()
  // Only identifiers and resource descriptions are read in this loop.
  for i in 0..<all.count {
    try autoreleasepool {
      let a = all.object(at: i)
      let key = a.localIdentifier
      if let row = index[key] {
        try require(seen.insert(key).inserted, "duplicate-in-library")
        try checkLive(row, a)
        skipped += 1
      } else if (current == nil && fresh.count < missing) || wanted.remove(key) != nil {
        try require(selected[key] == nil, "duplicate-selection")
        selected[key] = a
        fresh.append(key)
      }
    }
    if seen.count == index.count && fresh.count == missing { break }
  }
  try require(skipped == index.count, "archive-id-missing")
  try require(fresh.count == missing && wanted.isEmpty, "insufficient-items")
  let plan =
    current ?? Selection(volume: expectedVolume, start: index.count, target: limit, ids: fresh)
  let queue = Array(plan.ids.dropFirst(done))
  try require(Set(queue).isDisjoint(with: index.keys) && queue.count == missing, "overlap")
  total = queue.count
  if total == 0 || preview {
    if total == 0 && !preview && current != nil {
      // A prior run may have stopped just after the last durable append.
      try fm.removeItem(at: selectionURL)
    }
    report("complete")
    return
  }
  report("ready")
  for _ in 0..<600 {
    if fm.fileExists(atPath: base.appendingPathComponent("GO").path) { break }
    try checkStop()
    Thread.sleep(forTimeInterval: 1)
  }
  try require(fm.fileExists(atPath: base.appendingPathComponent("GO").path), "approval-timeout")
  try checkDrive()
  try checkStop()
  if current == nil {
    if !fm.fileExists(atPath: pending.path) {
      try fm.createDirectory(at: pending, withIntermediateDirectories: false)
    }
    try regular(pending, directory: true)
    try JSONEncoder().encode(plan).write(to: selectionURL, options: .withoutOverwriting)
  }
  let writer = try FileHandle(forWritingTo: seed)
  defer { try? writer.close() }
  var length = originalLength
  report("exporting")
  for (offset, key) in queue.enumerated() {
    try autoreleasepool {
      try checkDrive()
      try checkStop()
      guard index[key] == nil, let a = selected[key], a.localIdentifier == key else {
        throw Issue("overlap")
      }
      let n = count + offset + 1
      let video = a.mediaType == .video
      let live = a.mediaSubtypes.contains(.photoLive)
      let parts = originalParts(a)
      try require(
        parts.contains { $0.type == (video ? .video : .photo) }
          && (!live || parts.contains { $0.type == .pairedVideo }), "missing-original")
      var results = [[String: Any]]()
      for (j, part) in parts.enumerated() {
        try require(part.assetLocalIdentifier == key, "resource-identity")
        results.append(try addResource(part, n, j + 1))
      }
      let row: [String: Any] = [
        "index": n, "id": key, "created": a.creationDate.map { dates.string(from: $0) } ?? "",
        "kind": video ? "video" : "photo", "live": live, "files": results, "errors": [String](),
      ]
      let line = try json(row) + Data([10])
      let end = try writer.seekToEnd()
      try require(end == length, "concurrent-manifest-change")
      try writer.write(contentsOf: line)
      try writer.synchronize()
      length += UInt64(line.count)
      for (j, r) in parts.enumerated() {
        try? fm.removeItem(
          at: folder.appendingPathComponent(".pending/" + outputName(r, n, j + 1) + ".json"))
      }
      if video { videos += 1 } else { photos += 1 }
      if live { paired += 1 }
      report("exporting")
    }
  }
  try fm.removeItem(at: selectionURL)
  report("complete")
}
