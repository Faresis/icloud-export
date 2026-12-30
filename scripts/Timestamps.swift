import Darwin
import Foundation

enum TimestampError: Error { case invalidFile, updateFailed, mismatch }
struct FileTimes: Codable, Equatable {
  let birth, modified: Int
  let birthNS, modifiedNS: Int
  init(_ s: stat) {
    birth = s.st_birthtimespec.tv_sec
    modified = s.st_mtimespec.tv_sec
    birthNS = s.st_birthtimespec.tv_nsec
    modifiedNS = s.st_mtimespec.tv_nsec
  }
  init(seconds: Int) {
    birth = seconds
    modified = seconds
    birthNS = 0
    modifiedNS = 0
  }
}

func inspectFile(_ fd: Int32) throws -> stat {
  var s = stat()
  guard fstat(fd, &s) == 0, (s.st_mode & S_IFMT) == S_IFREG, s.st_nlink == 1 else {
    throw TimestampError.invalidFile
  }
  return s
}

// The file descriptor is read-only. Set only APFS birth and last-write times.
func setTimes(_ fd: Int32, _ times: FileTimes) throws {
  let old = try inspectFile(fd)
  if FileTimes(old) == times { return }
  var attr = attrlist()
  attr.bitmapcount = UInt16(ATTR_BIT_MAP_COUNT)
  attr.commonattr = attrgroup_t(ATTR_CMN_CRTIME | ATTR_CMN_MODTIME)
  var values = [
    timespec(tv_sec: times.birth, tv_nsec: times.birthNS),
    timespec(tv_sec: times.modified, tv_nsec: times.modifiedNS),
  ]
  let code = values.withUnsafeMutableBytes { raw in
    fsetattrlist(fd, &attr, raw.baseAddress!, raw.count, 0)
  }
  guard code == 0 else { throw TimestampError.updateFailed }
  let current = try inspectFile(fd)
  guard FileTimes(current) == times, old.st_size == current.st_size else {
    throw TimestampError.mismatch
  }
}

func setCaptureTime(_ file: URL, _ date: Date?) throws {
  guard let date = date else { return }
  let fd = open(file.path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
  guard fd >= 0 else { throw TimestampError.invalidFile }
  defer { close(fd) }
  try setTimes(fd, FileTimes(seconds: Int(floor(date.timeIntervalSince1970))))
}
