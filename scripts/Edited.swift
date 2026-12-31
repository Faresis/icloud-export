import AVFoundation
import CoreLocation
import CryptoKit
import Foundation
import Photos
import UniformTypeIdentifiers

var editStats = [String: Int64]()
private let edits = root.appendingPathComponent("Edited", isDirectory: true)
private let pendingEdits = edits.appendingPathComponent(".pending", isDirectory: true)
private let precise: ISO8601DateFormatter = {
  let f = ISO8601DateFormatter()
  f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
  return f
}()
private func editKey(_ a: PHAsset) throws -> String {
  guard let d = a.adjustmentTimestamp ?? a.modificationDate else { throw Issue("no-edit-version") }
  return digest(
    SHA256.hash(
      data: Data((a.localIdentifier + "|" + String(d.timeIntervalSince1970.bitPattern)).utf8)))
}
private struct EditFile: Codable {
  let key, id, file, created, sha256, contentType, source: String
  let bytes: Int64
  let type: Int
}
private struct EditReceipt: Codable {
  let record: EditFile
  let temp: String
}
private func directory(_ path: URL) throws {
  if !fm.fileExists(atPath: path.path) {
    try fm.createDirectory(at: path, withIntermediateDirectories: false)
  }
  try regular(path, directory: true)
}
private func validateEdit(_ f: EditFile, at path: URL) throws {
  try require(
    f.key.range(of: "^[a-f0-9]{64}-(5|6|10)$", options: .regularExpression) != nil
      && f.file.hasPrefix(f.key + ".")
      && f.file.range(of: #"^[a-f0-9]{64}-(5|6|10)\.[a-z0-9]{1,12}$"#, options: .regularExpression)
        != nil
      && f.bytes > 0, "edit-record")
  try regular(path)
  let size = try path.resourceValues(forKeys: [.fileSizeKey]).fileSize
  try require(Int64(size ?? -1) == f.bytes, "edit-size")
  let hash = try verify(path)
  try require(hash == f.sha256, "edit-checksum")
}
private func editDate(_ f: EditFile, _ url: URL) throws {
  guard !f.created.isEmpty else { return }
  guard let d = dates.date(from: f.created) else { throw Issue("edit-date") }
  try setCaptureTime(url, d)
}
// Ask PhotoKit specifically for the current image when no stored full-size rendition exists.
private func currentImage(_ a: PHAsset, _ tmp: URL) throws -> UTType {
  let o = PHImageRequestOptions()
  o.isNetworkAccessAllowed = true
  o.version = .current
  o.deliveryMode = .highQualityFormat
  let sem = DispatchSemaphore(value: 0)
  let lock = NSLock()
  var image: Data?
  var type: String?
  let manager = PHImageManager.default()
  requests += 1
  let ticket = manager.requestImageDataAndOrientation(for: a, options: o) { data, uti, _, info in
    if info?[PHImageResultIsDegradedKey] as? Bool == true { return }
    lock.lock()
    image = data
    type = uti
    lock.unlock()
    sem.signal()
  }
  if sem.wait(timeout: .now() + 900) == .timedOut {
    manager.cancelImageRequest(ticket)
    throw Issue("timeout")
  }
  lock.lock()
  defer { lock.unlock() }
  guard let data = image, !data.isEmpty, let t = type, let ut = UTType(t), ut.conforms(to: .image)
  else { throw Issue("no-current-image") }
  try data.write(to: tmp, options: .withoutOverwriting)
  let h = try verify(tmp)
  try require(h == digest(SHA256.hash(data: data)), "edit-checksum")
  return ut
}
// Use the current video composition only if a rendered file is not available.
private func currentMovie(_ a: PHAsset, _ tmp: URL) throws -> UTType {
  let o = PHVideoRequestOptions()
  o.isNetworkAccessAllowed = true
  o.version = .current
  o.deliveryMode = .highQualityFormat
  let sem = DispatchSemaphore(value: 0)
  let manager = PHImageManager.default()
  var session: AVAssetExportSession?
  requests += 1
  let ticket = manager.requestExportSession(
    forVideo: a, options: o, exportPreset: AVAssetExportPresetHighestQuality
  ) { value, _ in
    session = value
    sem.signal()
  }
  if sem.wait(timeout: .now() + 900) == .timedOut {
    manager.cancelImageRequest(ticket)
    throw Issue("timeout")
  }
  guard let export = session, export.supportedFileTypes.contains(.mov) else {
    throw Issue("no-current-video")
  }
  let done = DispatchSemaphore(value: 0)
  var success = false
  let task = Task {
    do {
      try await export.export(to: tmp, as: .mov)
      success = true
    } catch {}
    done.signal()
  }
  if done.wait(timeout: .now() + 3600) == .timedOut {
    task.cancel()
    throw Issue("timeout")
  }
  try require(success, "video-render-failed")
  return .quickTimeMovie
}
private func publishEdit(
  _ a: PHAsset, _ resource: PHAssetResource?, _ type: Int, _ key: String, _ created: String,
  _ writer: FileHandle
) throws -> EditFile {
  try checkDrive(resource)
  try checkStop()
  let receipt = pendingEdits.appendingPathComponent(key + ".json")
  if !fm.fileExists(atPath: receipt.path) {
    let tmp = pendingEdits.appendingPathComponent(".partial-" + UUID().uuidString)
    var keep = false
    defer { if !keep && fm.fileExists(atPath: tmp.path) { try? fm.removeItem(at: tmp) } }
    let format: UTType
    let source: String
    let amount: Int64
    let checksum: String
    if let r = resource {
      try require(
        r.assetLocalIdentifier == a.localIdentifier && r.type.rawValue == type, "wrong-render")
      try require(fm.createFile(atPath: tmp.path, contents: nil), "edit-stage")
      (amount, checksum) = try transfer(r, tmp, 1)
      format = r.contentType
      source = "fullSize"
    } else {
      try require(type == 5 || type == 6, "no-edited-motion")
      format = try type == 5 ? currentImage(a, tmp) : currentMovie(a, tmp)
      source = type == 5 ? "currentImage" : "currentMovie"
      amount = Int64(try tmp.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0)
      checksum = try verify(tmp)
    }
    try require(amount > 0, "empty")
    let ext = (format.preferredFilenameExtension ?? "bin").lowercased()
    try require(
      ext.range(of: "^[a-z0-9]{1,12}$", options: .regularExpression) != nil, "edit-extension")
    let f = EditFile(
      key: key, id: a.localIdentifier, file: key + "." + ext, created: created, sha256: checksum,
      contentType: format.identifier, source: source, bytes: amount, type: type)
    try require(!fm.fileExists(atPath: edits.appendingPathComponent(f.file).path), "edit-exists")
    try editDate(f, tmp)
    let stage = try FileHandle(forWritingTo: tmp)
    try stage.synchronize()
    try stage.close()
    let data = try JSONEncoder().encode(EditReceipt(record: f, temp: tmp.lastPathComponent))
    try data.write(to: receipt, options: .withoutOverwriting)
    keep = true
    let h = try FileHandle(forWritingTo: receipt)
    try h.synchronize()
    try h.close()
  }
  try regular(receipt)
  let saved = try JSONDecoder().decode(EditReceipt.self, from: Data(contentsOf: receipt))
  let file = saved.record
  try require(
    file.key == key && file.id == a.localIdentifier && file.type == type
      && saved.temp.hasPrefix(".partial-")
      && UUID(uuidString: String(saved.temp.dropFirst(9))) != nil, "edit-receipt")
  let final = edits.appendingPathComponent(file.file)
  if !fm.fileExists(atPath: final.path) {
    let tmp = pendingEdits.appendingPathComponent(saved.temp)
    try validateEdit(file, at: tmp)
    try fm.moveItem(at: tmp, to: final)
  } else {
    try validateEdit(file, at: final)
  }
  try editDate(file, final)
  let line = try JSONEncoder().encode(file) + Data([10])
  try writer.write(contentsOf: line)
  try writer.synchronize()
  try fm.removeItem(at: receipt)
  files += 1
  bytes += file.bytes
  return file
}

private func editOptions() -> PHFetchOptions {
  let opts = PHFetchOptions()
  opts.includeHiddenAssets = true
  opts.includeAllBurstAssets = true
  opts.prefetchAssetExtendedMetadata = true
  opts.wantsIncrementalChangeDetails = false
  return opts
}
private func editParts(_ asset: PHAsset) -> [PHAssetResource] {
  PHAssetResource.assetResources(for: asset).filter {
    [.fullSizePhoto, .fullSizeVideo, .fullSizePairedVideo].contains($0.type)
  }
}
private func editSignature(_ a: PHAsset, _ resources: [PHAssetResource]) -> [Int] {
  var types = Set(resources.map { $0.type.rawValue })
  types.insert(a.mediaType == .video ? 6 : 5)
  return types.sorted()
}
private func editAlbumMap(_ ids: Set<String>) throws -> ([String: [String]], Data) {
  var memberships = [String: [String]]()
  var albums = [[String: Any]]()
  let opts = PHFetchOptions()
  opts.includeHiddenAssets = true
  opts.includeAllBurstAssets = true
  let groups = PHAssetCollection.fetchAssetCollections(with: .album, subtype: .any, options: nil)
  for i in 0..<groups.count {
    try checkStop()
    autoreleasepool {
      let album = groups.object(at: i)
      let members = PHAsset.fetchAssets(in: album, options: opts)
      var n = 0
      for j in 0..<members.count {
        let key = members.object(at: j).localIdentifier
        if ids.contains(key) {
          memberships[key, default: []].append(album.localIdentifier)
          n += 1
        }
      }
      if n > 0 {
        albums.append([
          "id": album.localIdentifier, "name": album.localizedTitle ?? "", "archivedMembers": n,
        ])
      }
    }
  }
  return (memberships, try json(albums))
}
private func lineFor(
  _ a: PHAsset, version: String, original: CatalogRecord?, albumIDs: [String], created: String,
  components: [EditFile], state: String, error: String
) throws -> Data {
  let meta = a.extendedMetadata
  var row: [String: Any] = [
    "id": a.localIdentifier, "version": version, "created": created,
    "photosCreated": a.creationDate.map { precise.string(from: $0) } ?? "",
    "photosModified": a.modificationDate.map { precise.string(from: $0) } ?? "",
    "adjustmentTimestamp": a.adjustmentTimestamp.map { precise.string(from: $0) } ?? "",
    "kind": a.mediaType == .video ? "video" : "photo", "live": a.mediaSubtypes.contains(.photoLive),
    "hidden": a.isHidden, "favorite": a.isFavorite,
    "originalName": meta.originalFilename ?? original?.files.first?.originalName ?? "",
    "originalFiles": original?.files.map { $0.file } ?? [],
    "caption": meta.caption ?? "", "keywords": meta.keywords, "albumIDs": albumIDs, "state": state,
    "error": error,
    "width": a.pixelWidth, "height": a.pixelHeight, "duration": a.duration,
    "files": try JSONSerialization.jsonObject(with: JSONEncoder().encode(components)),
  ]
  if let loc = a.location, CLLocationCoordinate2DIsValid(loc.coordinate) {
    row["latitude"] = loc.coordinate.latitude
    row["longitude"] = loc.coordinate.longitude
    if loc.verticalAccuracy >= 0 { row["altitudeMeters"] = loc.altitude }
  }
  return try json(row) + Data([10])
}
func exportEdits() throws {
  try regular(root, directory: true)
  let log = root.appendingPathComponent("manifest.jsonl")
  try regular(log)
  let lock = try FileHandle(forReadingFrom: log)
  defer { try? lock.close() }
  try require(flock(lock.fileDescriptor, LOCK_EX | LOCK_NB) == 0, "archive-busy")
  try checkStop()
  report("matching-edits")
  let decoder = JSONDecoder()
  var originalsByID = [String: CatalogRecord]()
  let history = try Data(contentsOf: log)
  try require(history.last == 10, "partial-manifest")
  for line in history.split(separator: 10) {
    let r = try decoder.decode(CatalogRecord.self, from: line)
    try require(originalsByID.updateValue(r, forKey: r.id) == nil, "duplicate-original")
  }
  let opts = editOptions()
  opts.predicate = NSPredicate(
    format: "mediaType == %d OR mediaType == %d", PHAssetMediaType.image.rawValue,
    PHAssetMediaType.video.rawValue)
  opts.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: true)]
  let library = PHAsset.fetchAssets(with: opts)
  libraryCount = library.count
  var positions = [Int]()
  var ids = Set<String>()
  for i in 0..<library.count {
    try autoreleasepool {
      let a = library.object(at: i)
      if !a.hasAdjustments { return }
      try require(ids.insert(a.localIdentifier).inserted, "duplicate-edit")
      positions.append(i)
      editStats[a.mediaType == .video ? "videoItems" : "photoItems", default: 0] += 1
      if a.adjustmentTimestamp == nil { editStats["noEditTime", default: 0] += 1 }
      if originalsByID[a.localIdentifier] == nil { editStats["withoutOriginal", default: 0] += 1 }
    }
    if i % 5000 == 0 {
      try checkStop()
      report("matching-edits")
    }
  }
  total = positions.count
  let ledger = edits.appendingPathComponent("manifest.jsonl")
  var known = [String: EditFile]()
  if fm.fileExists(atPath: edits.path) {
    try regular(edits, directory: true)
    if fm.fileExists(atPath: ledger.path) {
      try regular(ledger)
      let raw = try Data(contentsOf: ledger)
      try require(raw.isEmpty || raw.last == 10, "partial-edit-row")
      for line in raw.split(separator: 10) {
        try autoreleasepool {
          let f = try decoder.decode(EditFile.self, from: line)
          try require(known.updateValue(f, forKey: f.key) == nil, "duplicate-edit-file")
          let path = edits.appendingPathComponent(f.file)
          try validateEdit(f, at: path)
          if !f.created.isEmpty {
            guard let dt = dates.date(from: f.created) else { throw Issue("edit-date") }
            let fd = open(path.path, O_RDONLY | O_NOFOLLOW)
            guard fd >= 0 else { throw Issue("edit-open") }
            defer { close(fd) }
            let ts = try FileTimes(inspectFile(fd))
            try require(
              ts == FileTimes(seconds: Int(dt.timeIntervalSince1970)), "edit-date-changed")
          }
          checked += 1
          if checked % 100 == 0 {
            try checkStop()
            report("checking-edited-files")
          }
        }
      }
    }
    let names = Set(known.values.map { $0.file })
    for name in try fm.contentsOfDirectory(atPath: edits.path)
    where !names.contains(name)
      && !["manifest.jsonl", "Manifests", "export-status.json", ".pending", ".DS_Store"].contains(
        name)
    {
      let receipt = pendingEdits.appendingPathComponent(
        (name as NSString).deletingPathExtension + ".json")
      try regular(receipt)
      let saved = try decoder.decode(EditReceipt.self, from: Data(contentsOf: receipt))
      try require(saved.record.file == name, "untracked-edit")
    }
  }
  try require(limit == total, "edited-count-changed")
  report("edited-ready")
  for _ in 0..<1200 {
    try checkStop()
    if fm.fileExists(atPath: base.appendingPathComponent("GO").path) { break }
    Thread.sleep(forTimeInterval: 1)
  }
  try require(fm.fileExists(atPath: base.appendingPathComponent("GO").path), "approval-timeout")
  try checkDrive()
  try directory(edits)
  try directory(pendingEdits)
  let runs = edits.appendingPathComponent("Manifests")
  try directory(runs)
  let run = runs.appendingPathComponent(
    dates.string(from: Date()).replacingOccurrences(of: ":", with: "-") + "-"
      + String(base.lastPathComponent.suffix(8)))
  try fm.createDirectory(at: run, withIntermediateDirectories: false)
  publishProgress = true
  report("edited-albums")
  let (memberships, albums) = try editAlbumMap(ids)
  try albums.write(to: run.appendingPathComponent("albums.json"), options: .withoutOverwriting)
  if !fm.fileExists(atPath: ledger.path) {
    try Data().write(to: ledger, options: .withoutOverwriting)
  }
  let writer = try FileHandle(forWritingTo: ledger)
  defer { try? writer.close() }
  _ = try writer.seekToEnd()
  let manifest = run.appendingPathComponent("items.jsonl")
  try Data().write(to: manifest, options: .withoutOverwriting)
  let entries = try FileHandle(forWritingTo: manifest)
  defer { try? entries.close() }
  var work = positions
  var cursor = 0
  var rowHash = SHA256()
  var consecutive = 0
  report("exporting")
  while cursor < work.count {
    let position = work[cursor]
    let retry = cursor >= total
    cursor += 1
    try autoreleasepool {
      try checkStop()
      try checkDrive()
      let listed = library.object(at: position)
      let id = listed.localIdentifier
      let a: PHAsset
      if retry {
        a =
          PHAsset.fetchAssets(withLocalIdentifiers: [id], options: editOptions()).firstObject
          ?? listed
      } else {
        a = listed
      }
      let original = originalsByID[id]
      let creation = original?.created ?? ""
      let created =
        creation.isEmpty ? (a.creationDate.map { dates.string(from: $0) } ?? "") : creation
      let version = try editKey(listed)
      let parts = editParts(a)
      var rowFiles = [EditFile]()
      var state = "skipped"
      var reason = ""
      do {
        let liveKey = try editKey(a)
        try require(liveKey == version && a.hasAdjustments, "edit-changed")
        for kind in editSignature(a, parts) {
          let key = version + "-" + String(kind)
          let choices = parts.filter { $0.type.rawValue == kind }
          try require(choices.count <= 1, "ambiguous-render")
          if let f = known[key] {
            try require(f.id == id && f.type == kind, "edit-overlap")
            if f.source == "fullSize", let r = choices.first {
              try require(
                (r.dataSize ?? 0) <= 0 || Int64(r.dataSize!) == f.bytes, "edit-source-changed")
            }
            rowFiles.append(f)
            continue
          }
          let f = try publishEdit(a, choices.first, kind, key, created, writer)
          known[key] = f
          rowFiles.append(f)
          state = "exported"
          if f.source != "fullSize" { editStats[f.source, default: 0] += 1 }
        }
      } catch {
        reason = message(error)
        let transient =
          reason.hasPrefix("PHPhotosErrorDomain") || reason.hasPrefix("NSURLErrorDomain")
          || [
            "timeout", "no-current-image", "no-current-video", "video-render-failed", "empty",
            "edit-changed", "ambiguous-render",
          ].contains(reason)
        if !transient { throw error }
        try checkDrive()
        consecutive += 1
        if !retry {
          deferred += 1
          retried += 1
          work.append(position)
          report("edit-deferred", reason)
          try require(consecutive < 100, "repeated-edit-failures")
          return
        }
        failed += 1
        state = "failed"
      }
      if retry { deferred -= 1 }
      if state != "failed" { consecutive = 0 }
      if state == "skipped" { skipped += 1 }
      if state == "exported" { if a.mediaType == .video { videos += 1 } else { photos += 1 } }
      if rowFiles.contains(where: { $0.type == 10 }) { paired += 1 }
      if created.isEmpty { editStats["undated", default: 0] += 1 }
      let line = try lineFor(
        a, version: version, original: original, albumIDs: memberships[id] ?? [], created: created,
        components: rowFiles, state: state, error: reason)
      try entries.write(contentsOf: line)
      rowHash.update(data: line)
      metadataItems += 1
      if metadataItems % 50 == 0 { try entries.synchronize() }
      report("exporting")
    }
  }
  try entries.synchronize()
  try writer.synchronize()
  try require(metadataItems == total && photos + videos + skipped + failed == total, "edit-count")
  let h = try verify(manifest)
  try require(h == digest(rowHash.finalize()), "edit-metadata-checksum")
  let ab = try verify(run.appendingPathComponent("albums.json"))
  try require(ab == digest(SHA256.hash(data: albums)), "album-checksum")
  let summary: [String: Any] = [
    "format": 1, "time": dates.string(from: Date()), "target": total, "exported": photos + videos,
    "skipped": skipped, "failed": failed, "newFiles": files, "bytes": bytes, "itemsSHA256": h,
    "albumsSHA256": ab, "editStats": editStats,
  ]
  try json(summary).write(
    to: run.appendingPathComponent("summary.json"), options: .withoutOverwriting)
  report(failed == 0 ? "complete" : "incomplete")
}
