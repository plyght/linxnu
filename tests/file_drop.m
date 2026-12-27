#import "../macos/file_drop.m"
#include <assert.h>
#include <poll.h>
#include <stdio.h>

@interface LXDropGesture : NSObject
@property (nonatomic, strong) NSPasteboard *draggingPasteboard;
@property (nonatomic, strong) id draggingSource;
@property (nonatomic) NSDragOperation draggingSourceOperationMask;
@end
@implementation LXDropGesture
@end

static void pump(const char *stage, int seconds, BOOL (^ready)(void)) {
    fprintf(stderr,"Waiting for %s\n",stage);
    NSTimeInterval limit = NSProcessInfo.processInfo.systemUptime + seconds;
    while (!ready()) {
        assert(NSProcessInfo.processInfo.systemUptime < limit);
        @autoreleasepool {
            [NSRunLoop.mainRunLoop runMode:NSDefaultRunLoopMode beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
        }
    }
}

static void offer(NSPasteboard *board, NSString *value, BOOL promised) {
    NSPasteboardItem *item = [NSPasteboardItem new];
    assert([item setString:value forType:NSPasteboardTypeFileURL]);
    assert([item setString:@"metadata" forType:@"com.apple.finder.pasteboardinfo"]);
    if (promised) assert([item setString:value forType:@"com.apple.pasteboard.promised-file-url"]);
    [board clearContents];
    assert([board writeObjects:@[item]]);
}

static uint32_t request(int peer, NSURL *source, NSData *expected) {
    pump("the read-only Finder descriptor", 10, ^BOOL{
        struct pollfd p = {.fd = peer, .events = POLLIN};
        return poll(&p,1,0) == 1;
    });
    unsigned char bytes[261];
    union { struct cmsghdr align; unsigned char data[CMSG_SPACE(2*sizeof(int))]; } control = {0};
    struct iovec io = {bytes,sizeof bytes};
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = control.data,
                         .msg_controllen = sizeof control.data};
    NSData *name = [source.lastPathComponent dataUsingEncoding:NSUTF8StringEncoding];
    assert(recvmsg(peer,&msg,MSG_DONTWAIT) == (ssize_t)name.length+5 && !(msg.msg_flags & (MSG_CTRUNC|MSG_TRUNC)));
    assert(bytes[0] == 'I' && !memcmp(bytes+5,name.bytes,name.length));
    uint32_t number;
    memcpy(&number,bytes+1,sizeof number);
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    assert(number && c && c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS &&
           c->cmsg_len == CMSG_LEN(sizeof(int)) && !CMSG_NXTHDR(&msg,c));
    int fd;
    memcpy(&fd,CMSG_DATA(c),sizeof fd);
    struct stat file, path;
    assert((fcntl(fd,F_GETFL) & O_ACCMODE) == O_RDONLY && !fstat(fd,&file) && !lstat(source.fileSystemRepresentation,&path));
    assert(file.st_dev == path.st_dev && file.st_ino == path.st_ino && file.st_size == (off_t)expected.length);
    NSFileHandle *handle = [[NSFileHandle alloc] initWithFileDescriptor:fd closeOnDealloc:NO];
    assert([[handle readDataToEndOfFileAndReturnError:NULL] isEqualToData:expected]);
    assert(!close(fd));
    return number;
}

static void reply(int peer, char status, uint32_t number, size_t length) {
    unsigned char bytes[6] = {(unsigned char)status};
    memcpy(bytes+1,&number,sizeof number);
    assert(send(peer,bytes,length,0) == (ssize_t)length);
}

static void rejectFiles(NSURL *folder, NSURL *source) {
    NSURL *other = [folder URLByAppendingPathComponent:@"other.bin"];
    const char *path = other.fileSystemRepresentation;
    assert(dropOpen(folder) < 0);
    assert(!symlink(source.fileSystemRepresentation,path));
    assert(dropOpen(other) < 0 && !unlink(path));
    assert(!link(source.fileSystemRepresentation,path));
    assert(dropOpen(source) < 0 && !unlink(path));
    assert(!mkfifo(path,0600));
    assert(dropOpen(other) < 0 && !unlink(path));
    int fd = open(path,O_CREAT|O_WRONLY|O_EXCL,0600);
    assert(fd >= 0 && !ftruncate(fd,(64 << 20)+1) && !close(fd));
    assert(dropOpen(other) < 0 && !unlink(path));
    NSData *alias = [source bookmarkDataWithOptions:NSURLBookmarkCreationSuitableForBookmarkFile
                    includingResourceValuesForKeys:nil relativeToURL:nil error:NULL];
    assert(alias && [NSURL writeBookmarkData:alias toURL:other options:0 error:NULL]);
    assert(dropOpen(other) < 0 && !unlink(path));
}

static void rejectGestures(LXFileDrop *drop, LXDropGesture *gesture, NSURL *file) {
    NSPasteboard *board = gesture.draggingPasteboard;
    id<NSDraggingInfo> drag = (id)gesture;
    for (NSString *value in @[@"https://invalid.example/test", @"file://invalid.example/test", @"file:///tmp/.hidden",
                              @"file:///tmp/trail%20", @"file:///tmp/a:b", @"file:///tmp/a%5Cb",
                              @"file:///tmp/a%0Ab", @"file:///tmp/subdir/", @"file:///tmp/a?b",
                              @"file:///tmp/a%00b", @"file:///tmp/one%2ftwo"]) {
        offer(board,value,NO);
        assert(![drop accepts:drag] && ![drop perform:drag]);
    }
    offer(board,file.absoluteString,YES);
    assert(![drop accepts:drag]);
    [board clearContents];
    assert(([board writeObjects:@[file,file.URLByDeletingLastPathComponent]]));
    assert(![drop accepts:drag]);
    offer(board,file.absoluteString,NO);
    gesture.draggingSource = [NSObject new];
    assert(![drop accepts:drag]);
    gesture.draggingSource = nil;
    gesture.draggingSourceOperationMask = NSDragOperationMove;
    assert(![drop perform:drag]);
    gesture.draggingSourceOperationMask = NSDragOperationCopy;
    assert([drop accepts:drag]);
}

int main(int argc, char **argv) {
    @autoreleasepool {
        assert(argc == 1 || argc == 2);
        [NSApplication sharedApplication];
        int pair[2] = {-1,-1};
        if (argc == 2) pair[0] = desktop_socket(argv[1],SOCK_DGRAM);
        else assert(!socketpair(AF_UNIX,SOCK_DGRAM,0,pair));
        assert(pair[0] >= 0);
        char folder[] = "/private/tmp/linxnu-drop-XXXXXX";
        assert(mkdtemp(folder));
        NSURL *root = [NSURL fileURLWithFileSystemRepresentation:folder isDirectory:YES relativeToURL:nil];
        NSURL *file = [root URLByAppendingPathComponent:@"Finder test.bin" isDirectory:NO];
        NSMutableData *contents = [NSMutableData dataWithLength:65537];
        for (NSUInteger i = 0; i < contents.length; ++i) ((unsigned char *)contents.mutableBytes)[i] = (unsigned char)i;
        assert([contents writeToURL:file options:NSDataWritingWithoutOverwriting error:NULL]);
        LXDropGesture *gesture = [LXDropGesture new];
        gesture.draggingPasteboard = [NSPasteboard pasteboardWithUniqueName];
        gesture.draggingSourceOperationMask = NSDragOperationCopy;
        id<NSDraggingInfo> drag = (id)gesture;
        __block char result = 0;
        LXFileDrop *drop = [[LXFileDrop alloc] initWithSocket:pair[0] completed:^(char status, NSString *name) {
            assert(!result && [name isEqualToString:@"Finder test.bin"]);
            fprintf(stderr,"Finder drop completed with %c\n",status);
            result = status;
        }];
        assert(drop);
        if (argc == 1) {
            rejectFiles(root,file);
            rejectGestures(drop,gesture,file);
            NSURL *moved = [root URLByAppendingPathComponent:@"moved.bin" isDirectory:NO];
            assert(!rename(file.fileSystemRepresentation,moved.fileSystemRepresentation));
            assert([drop perform:drag]);
            pump("rejection of a moved file", 10, ^BOOL{ return result != 0; });
            assert(result == 'E' && !rename(moved.fileSystemRepresentation,file.fileSystemRepresentation));
        }
        [gesture.draggingPasteboard clearContents];
        assert([gesture.draggingPasteboard writeObjects:@[file]]);
        NSURL *parsed = dropURL(drag);
        assert(parsed && [parsed.path isEqualToString:file.path]);
        struct stat info;
        assert(!fstatat(AT_FDCWD,parsed.fileSystemRepresentation,&info,AT_SYMLINK_NOFOLLOW_ANY));
        assert(S_ISREG(info.st_mode) && info.st_nlink == 1 && info.st_uid == geteuid());
        assert(!(info.st_flags & (UF_HIDDEN|SF_DATALESS)));
        NSDictionary *keys = [parsed resourceValuesForKeys:@[NSURLIsAliasFileKey,NSURLIsHiddenKey] error:NULL];
        assert([keys[NSURLIsAliasFileKey] isEqual:@NO] && [keys[NSURLIsHiddenKey] isEqual:@NO]);
        int probe = dropOpen(parsed);
        assert(probe >= 0 && !close(probe));
        uint32_t last = 0;
        for (const char *status = argc == 1 ? "ECFS" : "S"; *status; ++status) {
            result = 0;
            assert([drop accepts:drag] && [drop perform:drag]);
            assert(![drop accepts:drag] && ![drop perform:drag]);
            if (argc == 1) {
                uint32_t number = request(pair[1],file,contents);
                assert(number > last);
                reply(pair[1],'S',last,5);
                reply(pair[1],'X',number,5);
                reply(pair[1],'S',number,6);
                reply(pair[1],'S',number,4);
                reply(pair[1],*status,number,5);
                last = number;
            }
            pump("the matching reply", argc == 1 ? 10 : 65, ^BOOL{ return result != 0; });
            assert(result == *status);
        }
        [drop cancel];
        assert(![drop accepts:drag] && ![drop perform:drag]);
        [gesture.draggingPasteboard releaseGlobally];
        if (pair[1] >= 0) close(pair[1]);
        assert([[NSData dataWithContentsOfURL:file] isEqualToData:contents]);
        assert(!unlink(file.fileSystemRepresentation) && !rmdir(folder));
        puts("PASS one read-only Finder descriptor, name and matching Linux response");
        return 0;
    }
}
