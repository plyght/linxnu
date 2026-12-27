#import <Cocoa/Cocoa.h>
#import "channel.h"
#include <math.h>
#include <poll.h>
#include <stdio.h>
#include <sys/stat.h>
#include <sys/stdio.h>
#include <time.h>

_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "File promises need a little-endian host");
enum { LX_NAME_BYTES = 255, LX_FILE_BYTES = 64 * 1024 * 1024, LX_TRANSFER_MS = 30000 };

static BOOL fileNotice(int fd, char tag, uint32_t number, int stream) {
    unsigned char bytes[5] = {(unsigned char)tag};
    memcpy(bytes+1,&number,sizeof number);
    if (stream >= 0) return desktop_rights(fd,bytes,sizeof bytes,stream,-1);
    ssize_t n;
    do n = send(fd,bytes,sizeof bytes,MSG_DONTWAIT); while (n < 0 && errno == EINTR);
    return n == sizeof bytes;
}

static NSString *fileName(const unsigned char *bytes, size_t length) {
    if (!length || length > LX_NAME_BYTES || bytes[0] == '.' || memchr(bytes,0,length) ||
        memchr(bytes,'/',length) || memchr(bytes,':',length)) return nil;
    NSString *name = [[NSString alloc] initWithBytes:bytes length:length encoding:NSUTF8StringEncoding];
    if (!name.length || [name hasPrefix:@"."] ||
        [name rangeOfCharacterFromSet:NSCharacterSet.controlCharacterSet].location != NSNotFound) return nil;
    NSData *encoded = [name dataUsingEncoding:NSUTF8StringEncoding];
    return encoded.length == length && !memcmp(encoded.bytes,bytes,length) ? name : nil;
}

static int64_t fileTime(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC,&now)) return -1;
    return now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static ssize_t fileReceive(int source, void *bytes, size_t count, int64_t deadline) {
    struct pollfd wait = {.fd = source, .events = POLLIN};
    for (;;) {
        int64_t now = fileTime();
        if (now < 0 || now >= deadline) return -1;
        int ready = poll(&wait,1,(int)(deadline-now));
        if (ready < 0 && errno == EINTR) continue;
        if (ready <= 0) return -1;
        ssize_t n = recv(source,bytes,count,MSG_DONTWAIT);
        if (n < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) continue;
        return n;
    }
}

static BOOL fileTransfer(int source, int output) {
    int64_t start = fileTime();
    if (start < 0) return NO;
    int64_t deadline = start + LX_TRANSFER_MS;
    uint64_t size;
    for (size_t i = 0; i < sizeof size;) {
        ssize_t n = fileReceive(source,(char *)&size+i,sizeof size-i,deadline);
        if (n <= 0) return NO;
        i += (size_t)n;
    }
    if (size > LX_FILE_BYTES) return NO;
    unsigned char buffer[32768];
    while (size) {
        ssize_t n = fileReceive(source,buffer,MIN(size,sizeof buffer),deadline);
        if (n <= 0) return NO;
        for (ssize_t i = 0; i < n;) {
            ssize_t w = write(output,buffer+i,(size_t)(n-i));
            if (w < 0 && errno == EINTR) continue;
            if (w <= 0) return NO;
            i += w;
        }
        size -= (uint64_t)n;
    }
    return fileReceive(source,buffer,1,deadline) == 1 && buffer[0] == 'D' &&
           fileReceive(source,buffer,1,deadline) == 0;
}

@interface LXFilePromise : NSObject <NSDraggingSource,NSFilePromiseProviderDelegate>
@property (nonatomic, readonly) NSString *name;
- (instancetype)initWithSocket:(int)fd number:(uint32_t)number name:(NSString *)name;
- (NSFilePromiseProvider *)provider;
- (NSDraggingItem *)itemAt:(NSPoint)point;
- (void)cancel;
@end

@implementation LXFilePromise {
    int _socket, _reader;
    uint32_t _number;
    BOOL _claimed, _cancelled;
    NSFilePromiseProvider *_provider;
}
- (instancetype)initWithSocket:(int)fd number:(uint32_t)number name:(NSString *)name {
    self = [super init];
    if (!self) return nil;
    _reader = -1;
    _socket = fcntl(fd,F_DUPFD_CLOEXEC,3);
    if (_socket < 0) return nil;
    _number = number;
    _name = [name copy];
    return self;
}
- (void)dealloc {
    if (_socket >= 0) close(_socket);
}
- (void)retire {
    if (_socket >= 0) { close(_socket); _socket = -1; }
    _provider = nil;
}
- (NSFilePromiseProvider *)provider {
    if (_cancelled || _claimed) return nil;
    if (!_provider) {
        _provider = [[NSFilePromiseProvider alloc] initWithFileType:@"public.data" delegate:self];
        _provider.userInfo = self;
    }
    return _provider;
}
- (NSDraggingItem *)itemAt:(NSPoint)point {
    NSDraggingItem *item = [[NSDraggingItem alloc] initWithPasteboardWriter:[self provider]];
    NSDictionary *style = @{NSFontAttributeName:[NSFont systemFontOfSize:13],
                            NSForegroundColorAttributeName:NSColor.whiteColor};
    NSSize size = NSMakeSize(ceil([_name sizeWithAttributes:style].width)+20,26);
    NSString *name = _name;
    NSImage *label = [NSImage imageWithSize:size flipped:NO drawingHandler:^BOOL(NSRect rect) {
        [[NSColor colorWithWhite:0.15 alpha:0.9] setFill];
        [[NSBezierPath bezierPathWithRoundedRect:rect xRadius:7 yRadius:7] fill];
        [name drawAtPoint:NSMakePoint(10,5) withAttributes:style];
        return YES;
    }];
    [item setDraggingFrame:NSMakeRect(point.x-10,point.y-13,size.width,size.height) contents:label];
    return item;
}
- (NSDragOperation)draggingSession:(NSDraggingSession *)session sourceOperationMaskForDraggingContext:(NSDraggingContext)context {
    return context == NSDraggingContextOutsideApplication ? NSDragOperationCopy : NSDragOperationNone;
}
- (void)draggingSession:(NSDraggingSession *)session endedAtPoint:(NSPoint)point operation:(NSDragOperation)operation {
    if (operation != NSDragOperationCopy) { [self cancel]; return; }
    __weak LXFilePromise *weak = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,60*NSEC_PER_SEC),dispatch_get_main_queue(),^{
        LXFilePromise *promise = weak;
        if (!promise) return;
        @synchronized (promise) {
            if (!promise->_claimed) {
                promise->_cancelled = YES;
                [promise retire];
            }
        }
    });
}
- (void)cancel {
    @synchronized (self) {
        if (_cancelled) return;
        _cancelled = YES;
        if (_reader >= 0) shutdown(_reader,SHUT_RDWR);
        fileNotice(_socket,'C',_number,-1);
        [self retire];
    }
}
- (NSOperationQueue *)operationQueueForFilePromiseProvider:(NSFilePromiseProvider *)provider {
    static NSOperationQueue *queue;
    static dispatch_once_t once;
    dispatch_once(&once,^{
        queue = [NSOperationQueue new];
        queue.maxConcurrentOperationCount = 1;
    });
    return queue;
}
- (NSString *)filePromiseProvider:(NSFilePromiseProvider *)provider fileNameForType:(NSString *)type {
    return _name;
}
- (BOOL)deliver:(NSURL *)url {
    if (!url.isFileURL || (url.host.length && ![url.host isEqualToString:@"localhost"])) return NO;
    NSString *leaf = url.lastPathComponent;
    if (!leaf.length || [leaf hasPrefix:@"."] || [leaf containsString:@"/"]) return NO;
    int dir = open(url.URLByDeletingLastPathComponent.fileSystemRepresentation,O_RDONLY|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if (dir < 0) return NO;
    NSString *stage = [@".linxnu-" stringByAppendingString:NSUUID.UUID.UUIDString];
    const char *path = stage.fileSystemRepresentation;
    const char *name = leaf.fileSystemRepresentation;
    int output = -1, pair[2] = {-1,-1};
    struct stat created, current;
    BOOL copied = NO, identified = NO, published = NO;
    if (path && name && fstatat(dir,name,&current,AT_SYMLINK_NOFOLLOW) < 0 && errno == ENOENT)
        output = openat(dir,path,O_WRONLY|O_CREAT|O_EXCL|O_CLOEXEC|O_NOFOLLOW,0600);
    if (output >= 0) {
        identified = !fstat(output,&created);
        if (identified && !socketpair(AF_UNIX,SOCK_STREAM,0,pair)) {
            @synchronized (self) {
                if (!_cancelled && !fcntl(pair[0],F_SETFD,FD_CLOEXEC) && !fcntl(pair[1],F_SETFD,FD_CLOEXEC) &&
                    fileNotice(_socket,'P',_number,pair[1])) _reader = pair[0];
            }
            close(pair[1]);
            if (_reader >= 0) copied = fileTransfer(pair[0],output) && !fsync(output);
            @synchronized (self) { _reader = -1; }
            close(pair[0]);
        }
        if (close(output)) copied = NO;
        if (identified && !fstatat(dir,path,&current,AT_SYMLINK_NOFOLLOW) &&
            created.st_dev == current.st_dev && created.st_ino == current.st_ino) {
            @synchronized (self) {
                if (copied && !_cancelled) published = !renameatx_np(dir,path,dir,name,RENAME_EXCL);
            }
            if (!published) unlinkat(dir,path,0);
        }
    }
    close(dir);
    return published;
}
- (void)filePromiseProvider:(NSFilePromiseProvider *)provider writePromiseToURL:(NSURL *)url
          completionHandler:(void (^)(NSError *))completion {
    BOOL accepted;
    @synchronized (self) {
        accepted = !_claimed && !_cancelled && provider == _provider;
        if (accepted) _claimed = YES;
    }
    BOOL ok = accepted && [self deliver:url];
    if (accepted) @synchronized (self) { [self retire]; }
    completion(ok ? nil : [NSError errorWithDomain:NSCocoaErrorDomain code:NSFileWriteUnknownError userInfo:nil]);
}
@end

@interface LXFileRequests : NSObject
- (instancetype)initWithSocket:(int)fd ready:(void (^)(LXFilePromise *))ready;
- (void)arm;
- (void)cancel;
- (void)receive;
@end

@implementation LXFileRequests {
    int _socket;
    uint32_t _latest, _active;
    void (^_ready)(LXFilePromise *);
    dispatch_source_t _watch;
}
- (instancetype)initWithSocket:(int)fd ready:(void (^)(LXFilePromise *))ready {
    self = [super init];
    if (!self) return nil;
    _socket = fd;
    _ready = [ready copy];
    _watch = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ,fd,0,dispatch_get_main_queue());
    if (!_watch) { close(fd); return nil; }
    __weak LXFileRequests *weak = self;
    dispatch_source_set_event_handler(_watch,^{ [weak receive]; });
    dispatch_source_set_cancel_handler(_watch,^{ close(fd); });
    dispatch_resume(_watch);
    return self;
}
- (void)dealloc {
    [self cancel];
    if (_watch) dispatch_source_cancel(_watch);
}
- (void)arm {
    if (!_active && _latest < UINT32_MAX) {
        ++_latest;
        if (fileNotice(_socket,'A',_latest,-1)) _active = _latest;
    }
}
- (void)cancel {
    if (_active) fileNotice(_socket,'C',_active,-1);
    _active = 0;
}
- (void)receive {
    unsigned char packet[5+LX_NAME_BYTES+1];
    ssize_t n;
    do n = recv(_socket,packet,sizeof packet,MSG_DONTWAIT); while (n < 0 && errno == EINTR);
    if (!_active || n < 5 || packet[0] != 'R' || memcmp(packet+1,&_active,sizeof _active)) return;
    NSString *name = fileName(packet+5,(size_t)n-5);
    LXFilePromise *promise = name ? [[LXFilePromise alloc] initWithSocket:_socket number:_active name:name] : nil;
    if (!promise) { [self cancel]; return; }
    _active = 0;
    _ready(promise);
}
@end
