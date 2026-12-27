#import <Cocoa/Cocoa.h>
#import "channel.h"
#include <sys/mount.h>
#include <sys/stat.h>

_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "File drops need a little-endian host");

static NSURL *dropURL(id<NSDraggingInfo> sender) {
    if (sender.draggingSource || !(sender.draggingSourceOperationMask & NSDragOperationCopy)) return nil;
    NSArray<NSPasteboardItem *> *items = sender.draggingPasteboard.pasteboardItems;
    if (items.count != 1) return nil;
    NSPasteboardItem *item = items.firstObject;
    if (![item.types containsObject:NSPasteboardTypeFileURL] ||
        [item.types containsObject:@"com.apple.pasteboard.promised-file-url"]) return nil;
    for (NSString *type in NSFilePromiseReceiver.readableDraggedTypes)
        if (![type isEqualToString:NSPasteboardTypeFileURL] && [item.types containsObject:type]) return nil;
    NSString *value = [item stringForType:NSPasteboardTypeFileURL];
    if (value.length > 3*PATH_MAX || (![value hasPrefix:@"file:///"] && ![value hasPrefix:@"file://localhost/"]) ||
        [value containsString:@"%00"] || [value rangeOfString:@"%2f" options:NSCaseInsensitiveSearch].location != NSNotFound)
        return nil;
    NSURL *url = [NSURL URLWithString:value encodingInvalidCharacters:NO];
    if (!url.isFileURL || url.isFileReferenceURL || url.hasDirectoryPath || url.query || url.fragment) return nil;
    NSString *path = url.path, *name = url.lastPathComponent;
    if (![path hasPrefix:@"/"] || [path containsString:@"//"] || [path containsString:@"/../"] ||
        [path containsString:@"/./"] || [path hasPrefix:@"/net/"] || [path hasPrefix:@"/dev/"] ||
        [path rangeOfCharacterFromSet:NSCharacterSet.controlCharacterSet].location != NSNotFound ||
        !name.length || [name hasPrefix:@"."] || [name containsString:@":"] || [name containsString:@"\\"] ||
        ![name isEqualToString:[name stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet]] ||
        [name lengthOfBytesUsingEncoding:NSUTF8StringEncoding] > 255) return nil;
    return url;
}

static int dropOpen(NSURL *url) {
    const char *path = url.fileSystemRepresentation;
    struct stat before, opened, after;
    struct statfs volume;
    if (!path || fstatat(AT_FDCWD,path,&before,AT_SYMLINK_NOFOLLOW_ANY) || !S_ISREG(before.st_mode) ||
        before.st_nlink != 1 || before.st_uid != geteuid() || before.st_size < 0 || before.st_size > (64 << 20) ||
        (before.st_flags & (UF_HIDDEN|SF_DATALESS)) || statfs(path,&volume) || !(volume.f_flags & MNT_LOCAL)) return -1;
    NSDictionary *values = [url resourceValuesForKeys:@[NSURLIsAliasFileKey,NSURLIsHiddenKey] error:NULL];
    if (![values[NSURLIsAliasFileKey] isEqual:@NO] || ![values[NSURLIsHiddenKey] isEqual:@NO]) return -1;
    int fd = open(path,O_RDONLY|O_CLOEXEC|O_NOFOLLOW_ANY|O_NONBLOCK);
    if (fd < 0) return -1;
    if (!fstat(fd,&opened) && !fstatfs(fd,&volume) && (volume.f_flags & MNT_LOCAL) &&
        !fstatat(AT_FDCWD,path,&after,AT_SYMLINK_NOFOLLOW_ANY) &&
        opened.st_dev == before.st_dev && opened.st_ino == before.st_ino &&
        after.st_dev == before.st_dev && after.st_ino == before.st_ino &&
        after.st_size == before.st_size && after.st_nlink == 1 && after.st_uid == before.st_uid &&
        !(after.st_flags & (UF_HIDDEN|SF_DATALESS)) &&
        after.st_ctimespec.tv_sec == before.st_ctimespec.tv_sec &&
        after.st_ctimespec.tv_nsec == before.st_ctimespec.tv_nsec) return fd;
    close(fd);
    return -1;
}

@interface LXFileDrop : NSObject
- (instancetype)initWithSocket:(int)fd completed:(void (^)(char,NSString *))completed;
- (BOOL)accepts:(id<NSDraggingInfo>)sender;
- (BOOL)perform:(id<NSDraggingInfo>)sender;
- (void)cancel;
@end

@implementation LXFileDrop {
    int _socket;
    dispatch_source_t _watch;
    uint32_t _latest, _active;
    NSString *_name;
    BOOL _sent;
    void (^_completed)(char,NSString *);
}
- (instancetype)initWithSocket:(int)fd completed:(void (^)(char,NSString *))completed {
    self = [super init];
    int on = 1;
    if (!self || !completed || !lx_unnamed_socket(fd,SOCK_DGRAM) || fcntl(fd,F_SETFD,FD_CLOEXEC) ||
        setsockopt(fd,SOL_SOCKET,SO_NOSIGPIPE,&on,sizeof on)) {
        if (fd >= 0) close(fd);
        return nil;
    }
    _socket = fd;
    _completed = [completed copy];
    _watch = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ,fd,0,dispatch_get_main_queue());
    if (!_watch) { close(fd); return nil; }
    __weak LXFileDrop *weak = self;
    dispatch_source_set_event_handler(_watch,^{ [weak receive]; });
    dispatch_source_set_cancel_handler(_watch,^{ close(fd); });
    dispatch_resume(_watch);
    return self;
}
- (void)cancel {
    if (_watch) dispatch_source_cancel(_watch);
    _watch = nil;
    _completed = nil;
    _active = 0;
    _name = nil;
}
- (void)dealloc {
    [self cancel];
}
- (void)finish:(char)status {
    NSString *name = _name;
    _name = nil;
    _active = 0;
    _sent = NO;
    _completed(status,name);
}
- (void)receive {
    if (!_watch) return;
    for (unsigned i = 0; i < 16; ++i) {
        unsigned char bytes[6];
        struct iovec io = {bytes,sizeof bytes};
        struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1};
        ssize_t n = recvmsg(_socket,&msg,MSG_DONTWAIT);
        if (n < 0) {
            if (errno == EINTR) continue;
            return;
        }
        if (_active && _sent && n == 5 && !(msg.msg_flags & (MSG_TRUNC|MSG_CTRUNC)) &&
            !memcmp(bytes+1,&_active,sizeof _active) && memchr("SCEF",bytes[0],4)) {
            [self finish:bytes[0]];
            return;
        }
    }
}
- (BOOL)accepts:(id<NSDraggingInfo>)sender {
    return _watch && !_active && _latest < UINT32_MAX && dropURL(sender) != nil;
}
- (BOOL)perform:(id<NSDraggingInfo>)sender {
    if (!_watch || _active || _latest == UINT32_MAX) return NO;
    NSURL *url = dropURL(sender);
    if (!url) return NO;
    NSData *name = [url.lastPathComponent dataUsingEncoding:NSUTF8StringEncoding];
    if (!name.length || name.length > 255) return NO;
    _name = url.lastPathComponent;
    uint32_t number = ++_latest;
    _active = number;
    __weak LXFileDrop *weak = self;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{
        int fd = dropOpen(url);
        dispatch_async(dispatch_get_main_queue(),^{
            LXFileDrop *drop = weak;
            if (drop && drop->_active == number) {
                unsigned char packet[260] = {'I'};
                memcpy(packet+1,&number,sizeof number);
                memcpy(packet+5,name.bytes,name.length);
                drop->_sent = fd >= 0 && desktop_rights(drop->_socket,packet,5+name.length,fd,-1);
                if (!drop->_sent) [drop finish:'E'];
            }
            if (fd >= 0) close(fd);
        });
    });
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,60*NSEC_PER_SEC),dispatch_get_main_queue(),^{
        LXFileDrop *drop = weak;
        if (drop && drop->_active == number) [drop finish:drop->_sent ? 'F' : 'E'];
    });
    return YES;
}
@end
