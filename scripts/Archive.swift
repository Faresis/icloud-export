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
  var ids: [String]
  var fullLibrary: Bool? = nil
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
func checkLocal(_ part: Part, in directory: URL, trustedBefore: Date? = nil) throws {
  try require(
    part.file.range(
      of: #"^Originals/[0-9]{4,8}-[0-9]{2}\.[A-Za-z0-9]{1,12}$"#, options: .regularExpression)
      != nil,
    "invalid-file-path")
  let url = directory.appendingPathComponent(part.file)
  try regular(url)
  let size = try url.resourceValues(forKeys: [.fileSizeKey]).fileSize
  try require(part.bytes > 0 && Int64(size ?? -1) == part.bytes, "archived-size")
  if let cutoff = trustedBefore {
    let attrs = try url.resourceValues(forKeys: [
      .contentModificationDateKey, .attributeModificationDateKey,
    ])
    if let modified = attrs.contentModificationDate, let changed = attrs.attributeModificationDate,
      max(modified, changed) < cutoff
    {
      priorVerified += 1
      return
    }
  }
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
  // Optional quick restart of a known stopped run. All resources were hashed on write.
  // Refuse a changed checkpoint. Rehash recent and modified files and all pending receipts.
  var cutoff: Date?
  var previousCount = 0
  if full && selection != nil && fm.fileExists(atPath: base.appendingPathComponent("RESUME").path) {
    let prior = dir.appendingPathComponent("export-status.json")
    try regular(prior)
    guard
      let state = try JSONSerialization.jsonObject(with: Data(contentsOf: prior)) as? [String: Any],
      state["full"] as? Bool == true, state["target"] as? Int == selection?.target,
      state["stage"] as? String == "stopped"
        || (state["stage"] as? String == "incomplete"
          && state["detail"] as? String == "unavailable-originals"),
      let time = state["time"] as? String,
      let last = dates.date(from: time), let prevSkipped = state["skipped"] as? Int,
      let prevPhotos = state["photos"] as? Int, let prevVideos = state["videos"] as? Int
    else { throw Issue("checkpoint-mismatch") }
    previousCount = prevSkipped + prevPhotos + prevVideos
    try require(data.filter { $0 == 10 }.count == previousCount, "checkpoint-length")
    previousCancelTimeout = state["detail"] as? String == "cancel-timeout"
    cutoff = last.addingTimeInterval(-10)
  }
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
        try checkLocal(file, in: dir, trustedBefore: n <= previousCount - 20 ? cutoff : nil)
      }
      index[row.id] = row
      if n % 1000 == 0 {
        checked = n
        try checkStop()
        report("checking-files")
      }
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
  checked = n
  return n
}
func readPlan(_ dir: URL, start: Int, target: Int) throws -> Selection {
  let url = dir.appendingPathComponent(".pending/selection.json")
  try regular(url)
  let plan = try JSONDecoder().decode(Selection.self, from: Data(contentsOf: url))
  try require(
    plan.start == start
      && (full ? plan.fullLibrary == true : plan.target == target && plan.fullLibrary != true)
      && plan.volume == expectedVolume
      && plan.target >= start && plan.target <= 99_999_999 && plan.ids.count == plan.target - start
      && (full || plan.ids.count <= 1000)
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
      if message(error) == "cancel-timeout" || (full && j == 1 && message(error) == "timeout") {
        throw error
      }
      if attempt == 2 || fm.fileExists(atPath: receipt.path) { throw error }
      retried += 1
      report("retry", message(error))
      Thread.sleep(forTimeInterval: full ? Double([10, 60][attempt]) : Double(2 + attempt * 4))
      try checkDrive()
    }
  }
  throw Issue("transfer-failed")
}
// Recovery files are never counted as complete Live Photos in the main manifest.
func keepComponent(_ r: PHAssetResource, key: String, motion: Bool, date: Date?) throws {
  try checkDrive(r)
  try checkStop()
  let dir = root.appendingPathComponent("Live Photo Recovery")
  let records = dir.appendingPathComponent("Records")
  for folder in [dir, records] {
    if !fm.fileExists(atPath: folder.path) {
      try fm.createDirectory(at: folder, withIntermediateDirectories: false)
    }
    try regular(folder, directory: true)
  }
  let stem = digest(SHA256.hash(data: Data(key.utf8))) + (motion ? "-motion" : "-still")
  let ext = (outputName(r, 1, 1) as NSString).pathExtension
  let target = dir.appendingPathComponent(stem + "." + ext)
  let receipt = records.appendingPathComponent(stem + ".json")
  if !fm.fileExists(atPath: receipt.path) {
    try require(!fm.fileExists(atPath: target.path), "recovery-conflict")
    _ = try save(r, 1, 1, recovery: (target, receipt, key))
  }
  try regular(receipt)
  let data = try Data(contentsOf: receipt)
  let part = try JSONDecoder().decode(Part.self, from: data)
  guard let record = try JSONSerialization.jsonObject(with: data) as? [String: Any],
    record["assetID"] as? String == key, part.file == target.lastPathComponent,
    matches(part, r), part.bytes > 0
  else { throw Issue("recovery-mismatch") }
  if !fm.fileExists(atPath: target.path) {
    guard let temp = record["temp"] as? String, temp.hasPrefix(".partial-"),
      UUID(uuidString: String(temp.dropFirst(9))) != nil
    else { throw Issue("invalid-recovery-temp") }
    let tmp = root.appendingPathComponent(".pending/" + temp)
    try regular(tmp)
    let sum = try verify(tmp)
    try require(sum == part.sha256, "recovery-corrupt")
    try fm.moveItem(at: tmp, to: target)
  }
  try regular(target)
  let sum = try verify(target)
  try require(sum == part.sha256, "recovery-corrupt")
  try setCaptureTime(target, date)
  if motion { savedMotion += 1 } else { savedStills += 1 }
}
func recoverLive(_ asset: PHAsset) throws {
  let key = asset.localIdentifier
  let parts = PHAssetResource.assetResources(for: asset)
  let photos = parts.filter { $0.type == .photo && $0.assetLocalIdentifier == key }
  try require(photos.count == 1, "ambiguous-still")
  report("recovering-still")
  do { try keepComponent(photos[0], key: key, motion: false, date: asset.creationDate) } catch {
    guard message(error).hasPrefix("PHPhotosErrorDomain") || message(error) == "timeout" else {
      throw error
    }
    recoveryErrors += 1
  }
  try checkStop()
  report("checking-motion")
  // An alternate rendition is useful for recovery but cannot prove that the original is intact.
  var candidates = parts
  if !candidates.contains(where: {
    [.pairedVideo, .adjustmentBasePairedVideo, .fullSizePairedVideo].contains($0.type)
  }) {
    let options = PHLivePhotoRequestOptions()
    options.deliveryMode = .highQualityFormat
    options.isNetworkAccessAllowed = true
    options.version = .original
    let done = DispatchSemaphore(value: 0)
    let mutex = NSLock()
    var live: PHLivePhoto?
    let manager = PHImageManager.default()
    let ticket = manager.requestLivePhoto(
      for: asset, targetSize: PHImageManagerMaximumSize, contentMode: .default, options: options
    ) { result, info in
      if info?[PHImageResultIsDegradedKey] as? Bool == true { return }
      mutex.lock()
      live = result
      mutex.unlock()
      done.signal()
    }
    if done.wait(timeout: .now() + 20) == .timedOut { manager.cancelImageRequest(ticket) }
    mutex.lock()
    let rendition = live
    mutex.unlock()
    if let rendition = rendition { candidates += PHAssetResource.assetResources(for: rendition) }
  }
  for kind in [PHAssetResourceType.pairedVideo, .adjustmentBasePairedVideo, .fullSizePairedVideo] {
    if let r = candidates.first(where: { $0.type == kind }) {
      do {
        try keepComponent(r, key: key, motion: true, date: asset.creationDate)
        return
      } catch {
        guard message(error).hasPrefix("PHPhotosErrorDomain") || message(error) == "timeout" else {
          throw error
        }
        recoveryErrors += 1
      }
    }
  }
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
  let all = PHAsset.fetchAssets(with: opts)
  libraryCount = all.count
  let followup = base.appendingPathComponent("FOLLOWUP")
  let recover = full && fm.fileExists(atPath: base.appendingPathComponent("RECOVER").path)
  var additions = 0
  if fm.fileExists(atPath: followup.path) {
    guard full, let frozen = current, frozen.target == limit,
      let n = Int(
        try String(contentsOf: followup, encoding: .utf8).trimmingCharacters(
          in: .whitespacesAndNewlines)),
      (1...1000).contains(n), all.count >= limit + n
    else { throw Issue("invalid-followup") }
    additions = n
  }
  if full {
    limit = (current?.target ?? all.count) + additions
    try require(limit >= seedCount && limit <= 99_999_999, "unexpected-library-count")
  }
  let count = try auditArchive(root, into: &index, selection: current)
  try require(
    count >= seedCount && count <= limit
      && (current != nil || count == seedCount || count == limit), "baseline-count")
  let done = count - seedCount
  if additions > 0 {
    let reasons = pending.appendingPathComponent("deferred.json")
    try regular(reasons)
    let deferredIDs = try JSONDecoder().decode(
      [String: String].self, from: Data(contentsOf: reasons))
    let pendingNames = try fm.contentsOfDirectory(atPath: pending.path)
    try require(
      !deferredIDs.isEmpty && Set(deferredIDs.keys) == Set(current!.ids.dropFirst(done))
        && !pendingNames.contains(where: { $0.first?.isNumber == true }), "unresolved-receipts")
  }
  let originalLength = try lock.seekToEnd()
  let missing = limit - index.count
  try require(full || (0...1000).contains(missing), "invalid-batch-size")
  report("matching-library")
  var fresh = [String]()
  var extra = [String]()
  var wanted = Set(current.map { Array($0.ids.dropFirst(done)) } ?? [])
  var selected = [String: Int]()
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
        selected[key] = i
        fresh.append(key)
      } else if extra.count < additions {
        try require(selected[key] == nil, "duplicate-addition")
        extra.append(key)
        selected[key] = i
        if a.mediaType == .video { addedVideos += 1 }
        if a.mediaSubtypes.contains(.photoLive) { addedLive += 1 }
        for r in originalParts(a) { addedBytes += Int64(r.dataSize ?? 0) }
      }
    }
    if i % 5000 == 0 {
      try checkStop()
      report("matching-library")
    }
    if seen.count == index.count && fresh.count == missing { break }
  }
  try require(skipped == index.count, "archive-id-missing")
  try require(
    fresh.count + extra.count == missing && wanted.isEmpty && extra.count == additions,
    "insufficient-items")
  addedItems = extra.count
  var plan =
    current
    ?? Selection(
      volume: expectedVolume, start: index.count, target: limit, ids: fresh, fullLibrary: full)
  if additions > 0 {
    var ids = plan.ids
    ids.insert(contentsOf: extra, at: done)
    try require(ids.count == limit - seedCount && Set(ids).count == ids.count, "followup-conflict")
    plan = Selection(
      volume: expectedVolume, start: seedCount, target: limit, ids: ids, fullLibrary: true)
  }
  let queue = Array(plan.ids.dropFirst(done))
  try require(Set(queue).isDisjoint(with: index.keys) && queue.count == missing, "overlap")
  total = queue.count
  if total == 0 || preview {
    if !preview { try catalog(root) }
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
  if additions > 0 {
    // Preserve the exact prior incomplete run. Install a separate authorized selection atomically.
    let history = pending.appendingPathComponent("before-" + base.lastPathComponent)
    try fm.createDirectory(at: history, withIntermediateDirectories: false)
    for url in [
      selectionURL, pending.appendingPathComponent("deferred.json"),
      root.appendingPathComponent("export-status.json"),
    ] {
      try regular(url)
      try fm.copyItem(at: url, to: history.appendingPathComponent(url.lastPathComponent))
    }
    try JSONEncoder().encode(plan).write(to: selectionURL, options: .atomic)
  }
  if current == nil {
    if !fm.fileExists(atPath: pending.path) {
      try fm.createDirectory(at: pending, withIntermediateDirectories: false)
    }
    try regular(pending, directory: true)
    try JSONEncoder().encode(plan).write(to: selectionURL, options: .withoutOverwriting)
  }
  if full { publishProgress = true }
  let writer = try FileHandle(forWritingTo: seed)
  defer { try? writer.close() }
  var length = originalLength
  report("exporting")
  var work = queue
  var cursor = 0
  var unresolved = [String: String]()
  let held = pending.appendingPathComponent("deferred.json")
  if fm.fileExists(atPath: held.path) {
    try regular(held)
    let outstanding = Set(queue)
    unresolved = try JSONDecoder().decode([String: String].self, from: Data(contentsOf: held))
      .filter { outstanding.contains($0.key) }
    deferred = unresolved.count
  }
  func recordHeld() throws {
    deferred = unresolved.count
    try JSONEncoder().encode(unresolved).write(to: held, options: .atomic)
  }
  while cursor < work.count {
    let key = work[cursor]
    let secondPass = cursor >= queue.count
    cursor += 1
    try autoreleasepool {
      try checkDrive()
      try checkStop()
      guard index[key] == nil, let position = selected[key] else {
        throw Issue("overlap")
      }
      let a: PHAsset
      if secondPass {
        let options = PHFetchOptions()
        options.includeHiddenAssets = true
        options.includeAllBurstAssets = true
        a =
          PHAsset.fetchAssets(withLocalIdentifiers: [key], options: options).firstObject
          ?? all.object(at: position)
      } else {
        a = all.object(at: position)
      }
      try require(a.localIdentifier == key, "snapshot-change")
      let n = count + photos + videos + 1
      let video = a.mediaType == .video
      let live = a.mediaSubtypes.contains(.photoLive)
      let parts = originalParts(a)
      func postpone(_ reason: String) throws {
        let pos = n - 1 - seedCount
        try require(
          full && plan.ids.indices.contains(pos) && plan.ids[pos] == key, "defer-conflict")
        // Only defer before any component is installed for this item.
        let prefix = String(format: "%04d-", n)
        let pendingNames = try fm.contentsOfDirectory(atPath: pending.path)
        try require(!pendingNames.contains(where: { $0.hasPrefix(prefix) }), "unfinished-component")
        unresolved[key] = reason
        if !secondPass { work.append(key) }
        let item = plan.ids.remove(at: pos)
        plan.ids.append(item)
        try JSONEncoder().encode(plan).write(to: selectionURL, options: .atomic)
        try recordHeld()
        report("deferred", reason)
        try require(unresolved.count < 250, "many-unavailable")
      }
      if previousCancelTimeout && cursor == 1 && queue.count > 1 && unresolved[key] == nil {
        let prefix = String(format: "%04d-", n)
        let names = try fm.contentsOfDirectory(atPath: pending.path)
        if !names.contains(where: { $0.hasPrefix(prefix) }) {
          try postpone("previous-cancel-timeout")
          return
        }
      }
      let hasOriginal = parts.contains { $0.type == (video ? .video : .photo) }
      let hasMotion = !live || parts.contains { $0.type == .pairedVideo }
      if !hasOriginal || !hasMotion {
        let reason = !hasOriginal ? "missing-original" : "missing-live-video"
        if !full { throw Issue(reason) }
        if recover && live && hasOriginal && !hasMotion && secondPass {
          try recoverLive(a)
        }
        try postpone(reason)
        return
      }
      var results = [[String: Any]]()
      for (j, part) in parts.enumerated() {
        try require(part.assetLocalIdentifier == key, "resource-identity")
        do { results.append(try addResource(part, n, j + 1)) } catch {
          let code = message(error)
          if full && j == 0
            && (code == "timeout" || code.hasPrefix("PHPhotosErrorDomain-")
              || code.hasPrefix("PHPhotosErrorDomainPrivate-"))
          {
            try checkDrive()
            try postpone(code)
            return
          }
          throw error
        }
      }
      for (j, part) in parts.enumerated() {
        try setCaptureTime(
          originals.appendingPathComponent(outputName(part, n, j + 1)), a.creationDate)
      }
      let row: [String: Any] = [
        "index": n, "id": key, "created": a.creationDate.map { dates.string(from: $0) } ?? "",
        "undated": a.creationDate == nil,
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
      if unresolved.removeValue(forKey: key) != nil { try recordHeld() }
      if video { videos += 1 } else { photos += 1 }
      if live { paired += 1 }
      report("exporting")
    }
  }
  try catalog(root)
  if !unresolved.isEmpty {
    failed = unresolved.count
    report("incomplete", "unavailable-originals")
    return
  }
  try require(photos + videos == queue.count, "queue-mismatch")
  if fm.fileExists(atPath: held.path) { try fm.removeItem(at: held) }
  try fm.removeItem(at: selectionURL)
  report("complete")
}
