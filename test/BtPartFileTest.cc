#include "BtPartFile.h"

#include <cppunit/extensions/HelperMacros.h>

#include "DlAbortEx.h"
#include "FileEntry.h"
#include "MultiDiskAdaptor.h"

namespace aria2 {

class BtPartFileTest : public CppUnit::TestFixture {
  CPPUNIT_TEST_SUITE(BtPartFileTest);
  CPPUNIT_TEST(testPackedBoundaries);
  CPPUNIT_TEST(testSmallFile);
  CPPUNIT_TEST(testAlignedFile);
  CPPUNIT_TEST(testCrossEmptyFile);
  CPPUNIT_TEST(testRejectUnrelatedFile);
#ifndef __MINGW32__
  CPPUNIT_TEST(testRejectLinks);
#endif
  CPPUNIT_TEST_SUITE_END();

  const std::string path = A2_TEST_OUT_DIR "/aria2_BtPartFileTest/part.2";

public:
  void setUp() { File(path).remove(); }
  void tearDown()
  {
    File(path).remove();
    File(File(path).getDirname()).remove();
  }

  void testPackedBoundaries();
  void testSmallFile();
  void testAlignedFile();
  void testCrossEmptyFile();
  void testRejectUnrelatedFile();
#ifndef __MINGW32__
  void testRejectLinks();
#endif
};

CPPUNIT_TEST_SUITE_REGISTRATION(BtPartFileTest);

void BtPartFileTest::testPackedBoundaries()
{
  // Only the first and last 3 bytes of this large file can be shared.
  const int64_t length = (int64_t{1} << 33) + 6;
  FileEntry entry("skipped", length, 5);
  BtPartFile part(path, entry, 8);
  part.openFile();
  auto start = part.size();
  CPPUNIT_ASSERT(start > 0 && start < 128);
  const unsigned char data[] = "abcdef";
  part.writeData(data, 3, 0);
  CPPUNIT_ASSERT(!part.contains(length - 3, 3));
  part.writeData(data + 3, 3, length - 3);
  CPPUNIT_ASSERT_EQUAL(start + 6, part.size());
  CPPUNIT_ASSERT_THROW(part.writeData(data, 4, 0), DlAbortEx);
  CPPUNIT_ASSERT_THROW(part.writeData(data, 1, length), DlAbortEx);
  CPPUNIT_ASSERT_THROW(part.writeData(data, 1, -1), DlAbortEx);
  part.closeFile();

  BtPartFile reopened(path, entry, 8);
  reopened.enableReadOnly();
  reopened.openExistingFile();
  CPPUNIT_ASSERT(reopened.contains(0, 3));
  CPPUNIT_ASSERT(!reopened.contains(1, 3));
  CPPUNIT_ASSERT(reopened.contains(length - 3, 3));
  unsigned char buf[7] = {};
  CPPUNIT_ASSERT_EQUAL(ssize_t{3}, reopened.readData(buf, 6, 0));
  CPPUNIT_ASSERT_EQUAL(ssize_t{0}, reopened.readData(buf + 3, 3, 3));
  CPPUNIT_ASSERT_EQUAL(ssize_t{3}, reopened.readData(buf + 3, 3, length - 3));
  CPPUNIT_ASSERT_EQUAL(std::string("abcdef"), std::string((char*)buf));
}

void BtPartFileTest::testSmallFile()
{
  // A small file can be fully contained in one shared piece or straddle
  // two shared pieces. Both cases require a single, continuous mapping.
  const unsigned char data[] = "abcd";
  for (auto offset : {1, 6}) {
    BtPartFile part(path, FileEntry("small", 4, offset), 8);
    part.openFile();
    auto start = part.size();
    part.writeData(data, 4, 0);
    CPPUNIT_ASSERT_EQUAL(start + 4, part.size());
    part.closeFile();
    part.openFile();
    CPPUNIT_ASSERT(part.contains(0, 4));
    part.closeFile();
    CPPUNIT_ASSERT(File(path).remove());
  }
}

void BtPartFileTest::testAlignedFile()
{
  BtPartFile part(path, FileEntry("aligned", 16, 8), 8);
  part.openFile();
  unsigned char byte = 0;
  CPPUNIT_ASSERT_THROW(part.writeData(&byte, 1, 0), DlAbortEx);
  CPPUNIT_ASSERT_EQUAL(ssize_t{0}, part.readData(&byte, 1, 15));
}

void BtPartFileTest::testCrossEmptyFile()
{
  // All four files fit in one piece. The skipped zero-byte file needs
  // neither a writer nor an allocation, even when a write spans it.
  std::vector<std::shared_ptr<FileEntry>> files{
      std::make_shared<FileEntry>(path + ".a", 2, 0),
      std::make_shared<FileEntry>(path + ".empty", 0, 2),
      std::make_shared<FileEntry>(path + ".b", 3, 2),
      std::make_shared<FileEntry>(path + ".c", 3, 5)};
  files[1]->setRequested(false);
  files[2]->setRequested(false);
  MultiDiskAdaptor disk;
  disk.setFileEntries(files.begin(), files.end());
  disk.setPieceLength(8);
  disk.setPartFilePrefix(path + ".");
  disk.openFile();
  const unsigned char data[] = "abcdefgh";
  disk.writeData(data, 8, 0);
  disk.closeFile();
  disk.openFile();
  unsigned char buf[9] = {};
  CPPUNIT_ASSERT_EQUAL(ssize_t{8}, disk.readData(buf, 8, 0));
  CPPUNIT_ASSERT_EQUAL(std::string("abcdefgh"), std::string((char*)buf));
  disk.closeFile();
  CPPUNIT_ASSERT(!files[1]->exists());
  CPPUNIT_ASSERT(!files[2]->exists());
  CPPUNIT_ASSERT(File(path + ".3").remove());
  CPPUNIT_ASSERT(File(path + ".a").remove());
  CPPUNIT_ASSERT(File(path + ".c").remove());
}

void BtPartFileTest::testRejectUnrelatedFile()
{
  BtPartFile part(path, FileEntry("tiny", 4, 1), 8);
  part.openFile();
  part.closeFile();
  BtPartFile mismatch(path, FileEntry("other", 4, 2), 8);
  CPPUNIT_ASSERT_THROW(mismatch.openFile(), DlAbortEx);
  CPPUNIT_ASSERT_THROW(mismatch.initAndOpenFile(), DlAbortEx);
  part.openFile();
  part.closeFile();

  DefaultDiskWriter unrelated(path);
  unrelated.initAndOpenFile();
  const unsigned char bytes[] = "mine";
  unrelated.writeData(bytes, 4, 0);
  unrelated.closeFile();
  CPPUNIT_ASSERT_THROW(part.openFile(), DlAbortEx);
  CPPUNIT_ASSERT_EQUAL(int64_t{4}, File(path).size());
}

#ifndef __MINGW32__
void BtPartFileTest::testRejectLinks()
{
  BtPartFile part(path, FileEntry("tiny", 4, 1), 8);
  part.openFile();
  part.closeFile();
  auto alias = path + ".link";
  unlink(alias.c_str());
  CPPUNIT_ASSERT_EQUAL(0, link(path.c_str(), alias.c_str()));
  CPPUNIT_ASSERT_THROW(part.openFile(), DlAbortEx);
  CPPUNIT_ASSERT_EQUAL(0, unlink(alias.c_str()));

  CPPUNIT_ASSERT(File(path).renameTo(alias));
  CPPUNIT_ASSERT_EQUAL(0, symlink("part.2.link", path.c_str()));
  CPPUNIT_ASSERT_THROW(part.openFile(), DlAbortEx);
  CPPUNIT_ASSERT_EQUAL(0, unlink(path.c_str()));
  CPPUNIT_ASSERT_EQUAL(0, unlink(alias.c_str()));
}
#endif

} // namespace aria2
