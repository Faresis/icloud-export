import Darwin
// stdin contains a JSON list of local drive paths from drive.py. Print only totals.
import Foundation

let fm = FileManager.default
func placeholder(_ file: String) -> Bool {
  var info = stat()
  return lstat(file, &info) == 0 && info.st_mode & S_IFMT == S_IFREG
    && (info.st_flags & UInt32(SF_DATALESS)) != 0
}
func run() throws {
  let files = try JSONDecoder().decode(
    [String].self, from: FileHandle.standardInput.readDataToEndOfFile())
  var errors = 0
  // Interleave batches so the first unavailable item cannot block the entire request list.
  var active = [String]()
  var report = 0
  for (i, file) in files.enumerated() {
    if placeholder(file) {
      do {
        try autoreleasepool {
          try fm.startDownloadingUbiquitousItem(at: URL(fileURLWithPath: file))
        }
        active.append(file)
      } catch { errors += 1 }
    }
    if active.count >= 512 || i == files.count - 1 {
      let limit = Date().addingTimeInterval(i == files.count - 1 ? 120 : 40)
      repeat {
        active = active.filter { placeholder($0) }
        if active.count <= (i == files.count - 1 ? 0 : 128) { break }
        Thread.sleep(forTimeInterval: 1)
      } while Date() < limit
      if active.count >= 512 { active.removeAll() }
    }
    if i + 1 - report >= 2500 {
      report = i + 1
      print("Processed", report, "requests with", errors, "request errors")
      fflush(stdout)
    }
  }
  print(
    "Requested", files.count, "request errors", errors, "still offline",
    files.filter { placeholder($0) }.count)
}
do { try run() } catch {
  print("Download inventory failed")
  exit(1)
}
