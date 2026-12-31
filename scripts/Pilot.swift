import AppKit
import CryptoKit
import Photos
import UniformTypeIdentifiers

let app = NSApplication.shared
let fm = FileManager.default
let base = Bundle.main.bundleURL.deletingLastPathComponent()
let status = base.appendingPathComponent("status.json")
let args = CommandLine.arguments
let edited = args.count == 7 && args[1] == "--edited"
let preview = args.count == 7 && args[1] == "--preview"
let full = args.count == 7 && args[1] == "--full"
let metadataOnly = args.count == 7 && args[1] == "--metadata"
var metadataItems = 0
let extending =
  args.count == 7 && (preview || full || edited || metadataOnly || args[1] == "--extend")
guard extending || (args.count == 5 && args[1] == "--export-new-pilot"),
  let parsedVolume = UUID(uuidString: args[3]),
  let parsedLimit = Int(args[4]), (1...(extending ? 99_999_999 : 1000)).contains(parsedLimit)
else { exit(2) }
let expectedVolume: UUID = parsedVolume
var limit: Int = parsedLimit
let seedCount = extending ? (Int(args[6]) ?? 0) : 0
var skipped = 0
var checked = 0
var priorVerified = 0
var deferred = 0
var savedStills = 0
var savedMotion = 0
var recoveryErrors = 0
var addedItems = 0
var addedBytes: Int64 = 0
var addedVideos = 0
var addedLive = 0
var previousCancelTimeout = false
// The serial exporter can leave at most one unacknowledged cancellation behind.
var waitingForCancel: DispatchSemaphore?
var publishProgress = false
var destinationFreeBytes: Int64 = 0
var libraryCount = 0
var requests = 0
var unknownSizes = 0
func checkStop() throws {
  try require(
    !fm.fileExists(atPath: base.appendingPathComponent("STOP").path)
      && !(edited && fm.fileExists(atPath: root.appendingPathComponent("Edited/STOP").path))
      && !((full || edited) && fm.fileExists(atPath: root.appendingPathComponent("STOP").path)),
    "user-stop")
}
let mount = URL(fileURLWithPath: args[2], isDirectory: true)
guard mount.deletingLastPathComponent().path == "/Volumes",
  mount.resolvingSymlinksInPath().path == mount.path
else { exit(2) }
let root = extending ? URL(fileURLWithPath: args[5], isDirectory: true).standardizedFileURL : mount
guard !extending || (root.path.hasPrefix(mount.path + "/") && (1...limit).contains(seedCount))
else {
  exit(2)
}
let folder =
  extending
  ? root
  : mount.appendingPathComponent(
    "Photos Pilot - " + String(base.lastPathComponent.suffix(8)), isDirectory: true)
let originals = folder.appendingPathComponent("Originals", isDirectory: true)
var photos = 0
var videos = 0
var paired = 0
var files = 0
var failed = 0
var retried = 0
var total = 0
var bytes: Int64 = 0
let dates = ISO8601DateFormatter()
struct Issue: Error {
  let code: String
  init(_ s: String) { code = s }
}
func message(_ error: Error) -> String {
  if let x = error as? Issue { return x.code }
  let e = error as NSError
  let domain =
    [
      "NSCocoaErrorDomain", "PHPhotosErrorDomain", "PHPhotosErrorDomainPrivate",
      "NSPOSIXErrorDomain", "NSURLErrorDomain",
    ].contains(e.domain) ? e.domain : "other"
  return domain + "-" + String(e.code)
}
func json(_ obj: Any) throws -> Data {
  try JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys, .withoutEscapingSlashes])
}
func report(_ stage: String, _ detail: String = "") {
  var obj: [String: Any] = [
    "stage": stage, "detail": detail, "metadataItems": metadataItems, "checked": checked,
    "priorVerifiedFiles": priorVerified,
    "deferred": deferred, "archived": skipped + photos + videos,
    "recoveredStills": savedStills, "recoveredMotion": savedMotion,
    "recoveryErrors": recoveryErrors,
    "addedItems": addedItems, "addedBytes": addedBytes, "addedVideos": addedVideos,
    "addedLive": addedLive,
    "destinationFreeBytes": destinationFreeBytes,
    "total": total, "photos": photos,
    "videos": videos,
    "live": paired, "files": files, "failed": failed, "retries": retried, "bytes": bytes,
    "time": dates.string(from: Date()), "skipped": skipped, "requests": requests,
    "matchedWithoutSize": unknownSizes, "available": libraryCount, "target": limit, "full": full,
  ]
  if edited {
    obj["edited"] = true
    obj["editStats"] = editStats
  }
  try? json(obj).write(to: status, options: .atomic)
  if publishProgress && (stage != "exporting" || (photos + videos) % 20 == 0) {
    let progressRoot = edited ? root.appendingPathComponent("Edited") : root
    try? json(obj).write(
      to: progressRoot.appendingPathComponent("export-status.json"), options: .atomic)
  }
}
func checkDrive(_ resource: PHAssetResource? = nil) throws {
  // Photos manages its own local storage. Only the archive volume gates transfers.
  let attrs = try mount.resourceValues(forKeys: [
    .volumeUUIDStringKey, .volumeAvailableCapacityKey, .volumeIsLocalKey,
  ])
  guard attrs.volumeUUIDString?.uppercased() == expectedVolume.uuidString,
    attrs.volumeIsLocal == true
  else { throw Issue("wrong-volume") }
  destinationFreeBytes = Int64(attrs.volumeAvailableCapacity ?? 0)
  let expected = max(0, Int64(resource?.dataSize ?? 0))
  guard destinationFreeBytes - expected > 5_000_000_000 else { throw Issue("low-space") }
}
func digest(_ hash: SHA256.Digest) -> String { hash.map { String(format: "%02x", $0) }.joined() }
func verify(_ url: URL) throws -> String {
  let h = try FileHandle(forReadingFrom: url)
  defer { try? h.close() }
  var hash = SHA256()
  while let part = try h.read(upToCount: 1024 * 1024), !part.isEmpty { hash.update(data: part) }
  return digest(hash.finalize())
}
func outputName(_ r: PHAssetResource, _ number: Int, _ part: Int) -> String {
  let suffix = r.contentType.preferredFilenameExtension ?? "bin"
  let ext =
    suffix.range(of: "^[A-Za-z0-9]{1,12}$", options: .regularExpression) != nil
    ? suffix.lowercased() : "bin"
  return String(format: "%04d-%02d.", number, part) + ext
}
func transfer(_ r: PHAssetResource, _ tmp: URL, _ part: Int) throws -> (Int64, String) {
  let handle = try FileHandle(forWritingTo: tmp)
  let done = DispatchSemaphore(value: 0)
  let transferLock = NSLock()
  var discarded = false
  var issue: Error?
  var hash = SHA256()
  var count: Int64 = 0
  let options = PHAssetResourceRequestOptions()
  options.isNetworkAccessAllowed = true
  let manager = PHAssetResourceManager.default()
  requests += 1
  let ticket = manager.requestData(
    for: r, options: options,
    dataReceivedHandler: { data in
      transferLock.lock()
      defer { transferLock.unlock() }
      if discarded || issue != nil { return }
      do {
        try handle.write(contentsOf: data)
        hash.update(data: data)
        count += Int64(data.count)
      } catch { issue = error }
    },
    completionHandler: { error in
      transferLock.lock()
      defer { transferLock.unlock() }
      if let e = error { issue = e }
      done.signal()
    })
  if done.wait(timeout: .now() + 900) == .timedOut {
    manager.cancelDataRequest(ticket)
    if done.wait(timeout: .now() + 15) == .timedOut {
      // Ignore late chunks before closing this request's unique temporary file.
      transferLock.lock()
      discarded = true
      transferLock.unlock()
      try handle.close()
      guard (full || edited) && part == 1 && waitingForCancel?.wait(timeout: .now()) != .timedOut
      else {
        throw Issue("cancel-timeout")
      }
      waitingForCancel = done
      throw Issue("timeout")
    }
    issue = Issue("timeout")
  }
  try handle.synchronize()
  try handle.close()
  if let e = issue { throw e }
  guard count > 0 else { throw Issue("empty") }
  if let expected = r.dataSize, Int64(expected) > 0, Int64(expected) != count {
    throw Issue("size-mismatch")
  }
  let checksum = digest(hash.finalize())
  guard try verify(tmp) == checksum else { throw Issue("checksum-mismatch") }
  return (count, checksum)
}
func save(
  _ r: PHAssetResource, _ number: Int, _ part: Int,
  recovery: (url: URL, receipt: URL, key: String)? = nil
) throws -> [String: Any] {
  try checkDrive(r)
  let filename = outputName(r, number, part)
  let target = recovery?.url ?? originals.appendingPathComponent(filename)
  let staging = extending ? folder.appendingPathComponent(".pending") : originals
  let tmp = staging.appendingPathComponent(".partial-" + UUID().uuidString)
  guard fm.createFile(atPath: tmp.path, contents: nil) else { throw Issue("create-failed") }
  var preservePending = false
  defer { if !preservePending && fm.fileExists(atPath: tmp.path) { try? fm.removeItem(at: tmp) } }
  let (count, checksum) = try transfer(r, tmp, part)
  let record: [String: Any] = [
    "file": recovery?.url.lastPathComponent ?? ("Originals/" + filename),
    "originalName": r.filename ?? "", "type": r.type.rawValue,
    "bytes": count, "sha256": checksum, "contentType": r.contentType.identifier,
  ]
  if extending {
    var receipt = record
    receipt["temp"] = tmp.lastPathComponent
    receipt["assetID"] = recovery?.key ?? r.assetLocalIdentifier
    if recovery != nil { receipt["incompleteLivePhoto"] = true }
    let receiptURL = recovery?.receipt ?? staging.appendingPathComponent(filename + ".json")
    try json(receipt).write(to: receiptURL, options: .withoutOverwriting)
    preservePending = true
    let checkpoint = try FileHandle(forWritingTo: receiptURL)
    try checkpoint.synchronize()
    try checkpoint.close()
    try fm.moveItem(at: tmp, to: target)
  } else {
    try fm.moveItem(at: tmp, to: target)
  }
  if recovery == nil {
    bytes += count
    files += 1
  }
  return record
}
func run() throws {
  report("checking-volume")
  try checkDrive()
  if edited {
    let token = ProcessInfo.processInfo.beginActivity(
      options: [.userInitiated, .idleSystemSleepDisabled], reason: "Export edited Photos versions")
    defer { ProcessInfo.processInfo.endActivity(token) }
    try exportEdits()
    return
  }
  if metadataOnly {
    let token = ProcessInfo.processInfo.beginActivity(
      options: [.userInitiated, .idleSystemSleepDisabled], reason: "Save Photos metadata")
    defer { ProcessInfo.processInfo.endActivity(token) }
    try catalog(root, standalone: true)
    report("metadata-complete")
    return
  }
  report("selecting")
  let opts = PHFetchOptions()
  opts.predicate = NSPredicate(
    format: "(mediaType == %d OR mediaType == %d) AND creationDate != nil",
    PHAssetMediaType.image.rawValue, PHAssetMediaType.video.rawValue)
  opts.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: true)]
  if full {
    opts.predicate = NSPredicate(
      format: "(mediaType == %d OR mediaType == %d)", PHAssetMediaType.image.rawValue,
      PHAssetMediaType.video.rawValue)
  }
  opts.includeHiddenAssets = full
  opts.includeAllBurstAssets = true
  opts.wantsIncrementalChangeDetails = false
  if extending {
    let token = ProcessInfo.processInfo.beginActivity(
      options: [.userInitiated, .idleSystemSleepDisabled],
      reason: "Checking and extending the local Photos archive")
    defer { ProcessInfo.processInfo.endActivity(token) }
    try extendArchive(opts)
    return
  }
  opts.fetchLimit = limit
  let set = PHAsset.fetchAssets(with: opts)
  total = min(set.count, limit)
  guard total > 0 else { throw Issue("no-dated-items") }
  try fm.createDirectory(at: folder, withIntermediateDirectories: false)
  try fm.createDirectory(at: originals, withIntermediateDirectories: false)
  let manifest = folder.appendingPathComponent("manifest.jsonl")
  try Data().write(to: manifest, options: .withoutOverwriting)
  let log = try FileHandle(forWritingTo: manifest)
  defer { try? log.close() }
  let token = ProcessInfo.processInfo.beginActivity(
    options: [.userInitiated, .idleSystemSleepDisabled], reason: "Exporting the Photos sample")
  defer { ProcessInfo.processInfo.endActivity(token) }
  var consecutive = 0
  report("exporting")
  for idx in 0..<total {
    try autoreleasepool {
      try checkDrive()
      if fm.fileExists(atPath: base.appendingPathComponent("STOP").path) {
        throw Issue("user-stop")
      }
      let asset = set.object(at: idx)
      let isVideo = asset.mediaType == .video
      let live = asset.mediaSubtypes.contains(.photoLive)
      // Keep all original components. Never substitute an edited rendition.
      let resources = PHAssetResource.assetResources(for: asset).filter {
        [.photo, .alternatePhoto, .video, .pairedVideo, .audio].contains($0.type)
      }
      var results = [[String: Any]]()
      var errors = [String]()
      if !resources.contains(where: { $0.type == (isVideo ? .video : .photo) }) {
        errors.append("no-original")
      }
      if live && !resources.contains(where: { $0.type == .pairedVideo }) {
        errors.append("no-paired-video")
      }
      for (j, r) in resources.enumerated() {
        for attempt in 0...2 {
          do {
            results.append(try save(r, idx + 1, j + 1))
            try setCaptureTime(
              originals.appendingPathComponent(outputName(r, idx + 1, j + 1)), asset.creationDate)
            break
          } catch {
            let code = message(error)
            if attempt == 2 || results.count > j {
              errors.append(code)
              break
            }
            retried += 1
            report("retry", code)
            Thread.sleep(forTimeInterval: Double(2 + attempt * 4))
            try checkDrive()
          }
        }
      }
      let record: [String: Any] = [
        "index": idx + 1, "id": asset.localIdentifier,
        "created": asset.creationDate.map { dates.string(from: $0) } ?? "",
        "kind": isVideo ? "video" : "photo", "live": live, "files": results, "errors": errors,
      ]
      try log.write(contentsOf: try json(record) + Data([10]))
      if errors.isEmpty {
        if isVideo { videos += 1 } else { photos += 1 }
        if live { paired += 1 }
        consecutive = 0
      } else {
        failed += 1
        consecutive += 1
      }
      try log.synchronize()
      report("exporting", errors.first ?? "")
      if consecutive >= 5 { throw Issue("repeated-failures-" + (errors.first ?? "")) }
    }
  }
  try log.synchronize()
  if failed == 0 { try catalog(folder) }
  report(failed == 0 ? "complete" : "incomplete")
}
func start() {
  do { try checkDrive() } catch {
    report("stopped", message(error))
    exit(2)
  }
  report("awaiting-photos-access")
  PHPhotoLibrary.requestAuthorization(for: .readWrite) { access in
    guard access == .authorized else {
      report("access-unavailable", String(access.rawValue))
      exit(1)
    }
    DispatchQueue.global(qos: .userInitiated).async {
      do { try run() } catch {
        if full && requests > 0 && message(error) != "user-stop" { failed = 1 }
        report("stopped", message(error))
      }
      DispatchQueue.main.async { app.terminate(nil) }
    }
  }
}
app.setActivationPolicy(.accessory)
DispatchQueue.main.async {
  app.activate(ignoringOtherApps: true)
  start()
}
app.run()
