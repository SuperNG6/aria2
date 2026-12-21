#include "BtFileOwnership.h"

#include <cppunit/extensions/HelperMacros.h>

#include "File.h"
#include "TestUtil.h"

namespace aria2 {

class BtFileOwnershipTest : public CppUnit::TestFixture {
  CPPUNIT_TEST_SUITE(BtFileOwnershipTest);
  CPPUNIT_TEST(testCleanDirectories);
  CPPUNIT_TEST(testUnowned);
  CPPUNIT_TEST(testPaused);
  CPPUNIT_TEST(testReplacement);
#ifndef __MINGW32__
  CPPUNIT_TEST(testLinks);
#endif
  CPPUNIT_TEST_SUITE_END();

  BtFileOwnership ownership_;
  const std::string base_ = A2_TEST_OUT_DIR "/BtFileOwnershipTest";

  void create(const std::string& path)
  {
    CPPUNIT_ASSERT(!File(path).exists());
    ownership_.beforeCreate(path, base_);
    createFile(path, 0);
    ownership_.created(path);
    CPPUNIT_ASSERT(ownership_.owns(path));
  }

public:
  void setUp() { CPPUNIT_ASSERT(File(base_).mkdirs()); }

  void tearDown() { CPPUNIT_ASSERT(File(base_).remove()); }

  void testCleanDirectories()
  {
    const auto existing = base_ + "/existing";
    const auto created = existing + "/one/two";
    CPPUNIT_ASSERT(File(existing).mkdirs());
    create(created + "/a");
    create(created + "/b");
    CPPUNIT_ASSERT(ownership_.remove(created + "/a"));
    CPPUNIT_ASSERT(File(created).isDir());
    CPPUNIT_ASSERT(ownership_.remove(created + "/b"));
    CPPUNIT_ASSERT(!File(existing + "/one").exists());
    CPPUNIT_ASSERT(File(existing).remove());
  }

  void testUnowned()
  {
    const auto path = base_ + "/prior";
    createFile(path, 3);
    ownership_.beforeCreate(path, base_);
    ownership_.created(path);
    CPPUNIT_ASSERT(!ownership_.remove(path));
    CPPUNIT_ASSERT_EQUAL(int64_t{3}, File(path).size());
    CPPUNIT_ASSERT(File(path).remove());

    const auto outside = base_ + ".other";
    ownership_.beforeCreate(outside, base_);
    createFile(outside, 0);
    ownership_.created(outside);
    CPPUNIT_ASSERT(!ownership_.remove(outside));
    CPPUNIT_ASSERT(File(outside).remove());

    create(path);
    CPPUNIT_ASSERT(!BtFileOwnership().remove(path));
    CPPUNIT_ASSERT(ownership_.remove(path));
    CPPUNIT_ASSERT(!ownership_.remove(path));
  }

  void testPaused()
  {
    const auto path = base_ + "/download";
    create(path);
    createFile(path, 4);
    ownership_.pause();
    CPPUNIT_ASSERT(ownership_.owns(path));
    ownership_.resume();
    createFile(path, 8);
    ownership_.pause();
    CPPUNIT_ASSERT(ownership_.owns(path));

    // External edits during a pause revoke deletion rights, even on resume.
    createFile(path, 9);
    CPPUNIT_ASSERT(!ownership_.remove(path));
    ownership_.resume();
    CPPUNIT_ASSERT(!ownership_.remove(path));
    CPPUNIT_ASSERT(File(path).remove());
  }

  void testReplacement()
  {
    const auto path = base_ + "/download";
    create(path);
    CPPUNIT_ASSERT(File(path).renameTo(path + ".old"));
    createFile(path, 0);
    ownership_.pause();
    CPPUNIT_ASSERT(!ownership_.remove(path));
    CPPUNIT_ASSERT(File(path).remove());
    CPPUNIT_ASSERT(File(path + ".old").remove());
  }

#ifndef __MINGW32__
  void testLinks()
  {
    const auto dir = base_ + "/dir";
    const auto path = dir + "/download";
    const auto alias = dir + "/hard";
    create(path);
    CPPUNIT_ASSERT(link(path.c_str(), alias.c_str()) == 0);
    CPPUNIT_ASSERT(!ownership_.remove(path));
    CPPUNIT_ASSERT(unlink(alias.c_str()) == 0);

    // The final component has the same inode, but the parent is now a link.
    CPPUNIT_ASSERT(File(dir).renameTo(dir + ".old"));
    CPPUNIT_ASSERT(symlink("dir.old", dir.c_str()) == 0);
    CPPUNIT_ASSERT(!ownership_.remove(path));
    CPPUNIT_ASSERT(unlink(dir.c_str()) == 0);
    CPPUNIT_ASSERT(File(dir + ".old").renameTo(dir));

    CPPUNIT_ASSERT(File(path).renameTo(alias));
    CPPUNIT_ASSERT(symlink("hard", path.c_str()) == 0);
    CPPUNIT_ASSERT(!ownership_.remove(path));
    CPPUNIT_ASSERT(unlink(path.c_str()) == 0);
    CPPUNIT_ASSERT(File(alias).remove());
    CPPUNIT_ASSERT(File(dir).remove());
  }
#endif
};

CPPUNIT_TEST_SUITE_REGISTRATION(BtFileOwnershipTest);

} // namespace aria2
