import CryptoKit
import Foundation
import Photos

// Portable metadata is stored alongside the archive, never embedded in the media.
struct CatalogFile: Codable {
  let file, originalName, sha256: String
  let bytes: Int64
  let type: Int
}
struct CatalogRecord: Decodable {
  let id, created: String
  let files: [CatalogFile]
}
struct RecoveredRecord: Decodable {
  let assetID, file, originalName, sha256: String
  let type: Int
  let bytes: Int64
}
struct CatalogItem: Encodable {
  let id, created, photosCreated, photosModified: String
  let kind: String
  let live, favorite, hidden, edited: Bool
  let caption: String?
  let keywords, albumIDs: [String]
  let files: [CatalogFile]
  let recoveryOnly: Bool
}

func catalog(_ archive: URL, standalone: Bool = false) throws {
  try checkDrive()
  try regular(archive, directory: true)
  let manifest = archive.appendingPathComponent("manifest.jsonl")
  try regular(manifest)
  let lock = try FileHandle(forReadingFrom: manifest)
  defer { try? lock.close() }
  if standalone {
    try require(flock(lock.fileDescriptor, LOCK_SH | LOCK_NB) == 0, "archive-busy")
  }
  let data = try Data(contentsOf: manifest)
  try require(data.last == 10, "partial-manifest")
  let decoder = JSONDecoder()
  var assets = [String: [CatalogFile]]()
  var created = [String: String]()
  for line in data.split(separator: 10) {
    let row = try decoder.decode(CatalogRecord.self, from: line)
    try require(assets[row.id] == nil, "duplicate-asset")
    assets[row.id] = row.files
    created[row.id] = row.created
  }
  let recovery = archive.appendingPathComponent("Live Photo Recovery/Records")
  if fm.fileExists(atPath: recovery.path) {
    try regular(recovery, directory: true)
    for r in try fm.contentsOfDirectory(at: recovery, includingPropertiesForKeys: nil)
    where r.pathExtension == "json" {
      try regular(r)
      let part = try decoder.decode(RecoveredRecord.self, from: Data(contentsOf: r))
      let name = "Live Photo Recovery/" + part.file
      let file = CatalogFile(
        file: name, originalName: part.originalName, sha256: part.sha256, bytes: part.bytes,
        type: part.type)
      assets[part.assetID, default: []].append(file)
    }
  }
  if standalone { try require(assets.count == limit, "catalog-count") }
  report("reading-albums")
  var memberships = [String: [String]]()
  var albums = [[String: Any]]()
  let opts = PHFetchOptions()
  opts.includeHiddenAssets = true
  opts.includeAllBurstAssets = true
  opts.wantsIncrementalChangeDetails = false
  let groups = PHAssetCollection.fetchAssetCollections(with: .album, subtype: .any, options: nil)
  for i in 0..<groups.count {
    try checkStop()
    autoreleasepool {
      let album = groups.object(at: i)
      let members = PHAsset.fetchAssets(in: album, options: opts)
      var n = 0
      for j in 0..<members.count {
        let key = members.object(at: j).localIdentifier
        if assets[key] != nil {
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
  let metadata = archive.appendingPathComponent("Metadata")
  if !fm.fileExists(atPath: metadata.path) {
    try fm.createDirectory(at: metadata, withIntermediateDirectories: false)
  }
  try regular(metadata, directory: true)
  let stage = metadata.appendingPathComponent(".building-" + UUID().uuidString)
  try fm.createDirectory(at: stage, withIntermediateDirectories: false)
  let dest = stage.appendingPathComponent("assets.jsonl")
  try Data().write(to: dest, options: .withoutOverwriting)
  let writer = try FileHandle(forWritingTo: dest)
  defer { try? writer.close() }
  let encoder = JSONEncoder()
  encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
  let precision = ISO8601DateFormatter()
  precision.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
  opts.prefetchAssetExtendedMetadata = true
  let all = PHAsset.fetchAssets(with: opts)
  var counts = [
    "albums": albums.count, "favorites": 0, "withCaption": 0, "withKeywords": 0, "inAlbums": 0,
    "undated": 0, "recoveryOnly": 0, "files": 0, "dateDifferences": 0,
  ]
  var buffer = Data()
  var digestStream = SHA256()
  report("writing-metadata")
  for i in 0..<all.count {
    if i % 2000 == 0 {
      try checkDrive()
      try checkStop()
      report("writing-metadata")
    }
    try autoreleasepool {
      let a = all.object(at: i)
      let id = a.localIdentifier
      guard let files = assets.removeValue(forKey: id) else { return }
      let ext = a.extendedMetadata
      let photoDate = a.creationDate.map { dates.string(from: $0) } ?? ""
      let recorded = created[id] ?? ""
      let applied = recorded.isEmpty ? photoDate : recorded
      let ids = memberships[id] ?? []
      let item = CatalogItem(
        id: id, created: applied,
        photosCreated: a.creationDate.map { precision.string(from: $0) } ?? "",
        photosModified: a.modificationDate.map { precision.string(from: $0) } ?? "",
        kind: a.mediaType == .video ? "video" : "photo",
        live: a.mediaSubtypes.contains(.photoLive), favorite: a.isFavorite, hidden: a.isHidden,
        edited: a.hasAdjustments,
        caption: ext.caption, keywords: ext.keywords, albumIDs: ids, files: files,
        recoveryOnly: created[id] == nil)
      if a.isFavorite { counts["favorites"]! += 1 }
      if !(ext.caption ?? "").isEmpty { counts["withCaption"]! += 1 }
      if !ext.keywords.isEmpty { counts["withKeywords"]! += 1 }
      if !ids.isEmpty { counts["inAlbums"]! += 1 }
      if applied.isEmpty { counts["undated"]! += 1 }
      if created[id] == nil { counts["recoveryOnly"]! += 1 }
      if !recorded.isEmpty && recorded != photoDate { counts["dateDifferences"]! += 1 }
      counts["files"]! += files.count
      buffer.append(try encoder.encode(item))
      buffer.append(10)
      if buffer.count >= 1_048_576 {
        digestStream.update(data: buffer)
        try writer.write(contentsOf: buffer)
        buffer.removeAll(keepingCapacity: true)
      }
      metadataItems += 1
    }
  }
  try require(assets.isEmpty, "library-items-missing")
  digestStream.update(data: buffer)
  try writer.write(contentsOf: buffer)
  try writer.synchronize()
  let catalogDigest = digest(digestStream.finalize())
  let diskDigest = try verify(dest)
  try require(catalogDigest == diskDigest, "metadata-digest")
  let albumData = try json(albums)
  try albumData.write(to: stage.appendingPathComponent("albums.json"), options: .withoutOverwriting)
  counts["items"] = metadataItems
  let stamp = dates.string(from: Date())
  let summary: [String: Any] = [
    "format": 1, "time": stamp, "counts": counts, "assetsSHA256": catalogDigest,
    "albumsSHA256": digest(SHA256.hash(data: albumData)),
    "manifestSHA256": digest(SHA256.hash(data: data)),
  ]
  try json(summary).write(
    to: stage.appendingPathComponent("summary.json"), options: .withoutOverwriting)
  let final = metadata.appendingPathComponent(
    stamp.replacingOccurrences(of: ":", with: "-") + "-" + String(base.lastPathComponent.suffix(8)))
  try checkDrive()
  try fm.moveItem(at: stage, to: final)
}
