#import "../macos/file_promise.m"
#include <assert.h>

static int notice(int fd, char tag, uint32_t number) {
    struct pollfd poller = {.fd = fd, .events = POLLIN};
    assert(poll(&poller,1,5000) == 1);
    unsigned char bytes[6];
    union { struct cmsghdr align; unsigned char data[CMSG_SPACE(sizeof(int)*2)]; } control = {0};
    struct iovec io = {bytes,sizeof bytes};
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = control.data,
                         .msg_controllen = sizeof control.data};
    assert(recvmsg(fd,&msg,MSG_DONTWAIT) == 5 && !(msg.msg_flags & (MSG_CTRUNC|MSG_TRUNC)));
    assert(bytes[0] == tag && !memcmp(bytes+1,&number,sizeof number));
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    if (tag != 'P') { assert(!c); return -1; }
    assert(c && c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS &&
           c->cmsg_len == CMSG_LEN(sizeof(int)) && !CMSG_NXTHDR(&msg,c));
    int stream;
    memcpy(&stream,CMSG_DATA(c),sizeof stream);
    assert(lx_unnamed_socket(stream,SOCK_STREAM));
    return stream;
}

static void ready(LXFileRequests *requests, int fd, uint32_t number, const char *name) {
    unsigned char bytes[261] = {'R'};
    size_t length = strlen(name);
    assert(length <= sizeof bytes-5);
    memcpy(bytes+1,&number,sizeof number);
    memcpy(bytes+5,name,length);
    assert(send(fd,bytes,length+5,0) == (ssize_t)length+5);
    [requests receive];
}

static BOOL fulfill(NSFilePromiseProvider *provider, NSURL *url, int fd, uint32_t number,
                    uint64_t size, const char *body, size_t length, BOOL race) {
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block BOOL ok = NO;
    id<NSFilePromiseProviderDelegate> delegate = provider.delegate;
    assert(delegate);
    NSOperationQueue *queue = [delegate operationQueueForFilePromiseProvider:provider];
    assert(queue != NSOperationQueue.mainQueue);
    [queue addOperationWithBlock:^{
        [delegate filePromiseProvider:provider writePromiseToURL:url completionHandler:^(NSError *error) {
            ok = error == nil;
            dispatch_semaphore_signal(done);
        }];
    }];
    if (number) {
        int peer = notice(fd,'P',number);
        if (race) assert([@"keep" writeToURL:url atomically:NO encoding:NSUTF8StringEncoding error:NULL]);
        assert(write(peer,&size,3) == 3);
        unsigned char bytes[64];
        assert(length <= sizeof bytes-5);
        memcpy(bytes,(unsigned char *)&size+3,5);
        memcpy(bytes+5,body,length);
        assert(write(peer,bytes,length+5) == (ssize_t)length+5);
        close(peer);
    }
    assert(!dispatch_semaphore_wait(done,dispatch_time(DISPATCH_TIME_NOW,5*NSEC_PER_SEC)));
    char c;
    assert(recv(fd,&c,1,MSG_DONTWAIT) < 0 && (errno == EAGAIN || errno == EWOULDBLOCK));
    return ok;
}

static void mountedDocument(const char *arg) {
    int fd = desktop_socket(arg,SOCK_DGRAM);
    assert(fd >= 0);
    __block LXFilePromise *promise = nil;
    LXFileRequests *requests = [[LXFileRequests alloc] initWithSocket:fd ready:^(LXFilePromise *p) {
        promise = p;
    }];
    [requests arm];
    assert(write(STDOUT_FILENO,"A",1) == 1);
    struct pollfd poller = {.fd = fd, .events = POLLIN};
    assert(poll(&poller,1,20000) == 1);
    [requests receive];
    NSFilePromiseProvider *provider = [promise provider];
    NSString *name = [promise filePromiseProvider:provider fileNameForType:provider.fileType];
    assert([name isEqualToString:@"notes.txt"] && provider.delegate == promise);
    assert(write(STDOUT_FILENO,"R",1) == 1);
    char drop;
    assert(read(STDIN_FILENO,&drop,1) == 1 && drop == 'D');
    NSDraggingSession *session = nil;
    [promise draggingSession:session endedAtPoint:NSZeroPoint operation:NSDragOperationCopy];
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block BOOL delivered = NO;
    NSURL *url = [NSURL fileURLWithPath:name];
    [[promise operationQueueForFilePromiseProvider:provider] addOperationWithBlock:^{
        [promise filePromiseProvider:provider writePromiseToURL:url completionHandler:^(NSError *error) {
            delivered = error == nil;
            dispatch_semaphore_signal(done);
        }];
    }];
    assert(!dispatch_semaphore_wait(done,dispatch_time(DISPATCH_TIME_NOW,20*NSEC_PER_SEC)));
    assert(delivered);
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc == 2) { mountedDocument(argv[1]); return 0; }
        assert(argc == 1);
        const char *bad[] = {"",".","..",".hidden","/","a/b","a:b","a\n","\x7f","\xc2\x85","\xff"};
        for (size_t i = 0; i < sizeof bad / sizeof *bad; ++i)
            assert(!fileName((const unsigned char *)bad[i],strlen(bad[i])));
        assert(!fileName((const unsigned char *)"a\0b",3));
        unsigned char longName[256];
        memset(longName,'a',sizeof longName);
        assert(fileName(longName,255) && !fileName(longName,256));
        char folder[] = "/tmp/linxnu-promise-XXXXXX";
        assert(mkdtemp(folder));
        NSURL *root = [NSURL fileURLWithPath:[NSString stringWithUTF8String:folder] isDirectory:YES];
        NSURL *result = [root URLByAppendingPathComponent:@"result.bin"];
        NSURL *other = [root URLByAppendingPathComponent:@"other.bin"];
        int channel[2];
        assert(!socketpair(AF_UNIX,SOCK_DGRAM,0,channel));
        int peer = channel[1];
        __block LXFilePromise *promise = nil;
        LXFileRequests *requests = [[LXFileRequests alloc] initWithSocket:channel[0] ready:^(LXFilePromise *p) {
            promise = p;
        }];
        assert(requests);
        [requests arm];
        [requests arm];
        notice(peer,'A',1);
        [requests cancel];
        notice(peer,'C',1);
        [requests arm];
        notice(peer,'A',2);
        ready(requests,peer,1,"late.bin");
        assert(!promise);
        ready(requests,peer,2,"../bad");
        notice(peer,'C',2);
        assert(!promise);
        NSDraggingSession *session = nil;
        for (uint32_t i = 3; i <= 10; ++i) {
            promise = nil;
            [requests arm];
            notice(peer,'A',i);
            ready(requests,peer,i,"café.bin");
            assert(promise);
            NSFilePromiseProvider *provider = [promise provider];
            assert([[promise filePromiseProvider:provider fileNameForType:provider.fileType] isEqualToString:@"café.bin"]);
            [requests cancel];
            [promise draggingSession:session endedAtPoint:NSZeroPoint operation:i == 3 ? NSDragOperationNone : NSDragOperationCopy];
            if (i == 3) {
                notice(peer,'C',i);
                assert(!fulfill(provider,result,peer,0,0,"",0,NO));
            } else if (i == 4) {
                assert(!fulfill(provider,result,peer,i,6,"part",4,NO));
            } else if (i == 5) {
                assert(!fulfill(provider,result,peer,i,2,"abDD",4,NO));
            } else if (i == 6) {
                assert(!fulfill(provider,result,peer,i,LX_FILE_BYTES+1,"",0,NO));
            } else if (i == 7) {
                assert(!fulfill(provider,result,peer,i,1,"x",1,NO));
            } else if (i == 8) {
                assert(fulfill(provider,result,peer,i,3,"a\0bD",4,NO));
                assert(!fulfill(provider,other,peer,0,0,"",0,NO));
            } else if (i == 9) {
                assert(!fulfill(provider,result,peer,0,0,"",0,NO));
            } else {
                assert(!fulfill(provider,other,peer,i,1,"xD",2,YES));
            }
            NSArray *entries = [NSFileManager.defaultManager contentsOfDirectoryAtPath:root.path error:NULL];
            assert(entries && entries.count == (i < 8 ? 0 : i < 10 ? 1 : 2));
        }
        struct stat st;
        assert(!lstat(result.fileSystemRepresentation,&st) && S_ISREG(st.st_mode) && (st.st_mode & 0777) == 0600);
        assert([[NSData dataWithContentsOfURL:result] isEqualToData:[NSData dataWithBytes:"a\0b" length:3]]);
        assert([[NSData dataWithContentsOfURL:other] isEqualToData:[NSData dataWithBytes:"keep" length:4]]);
        assert(!unlink(result.fileSystemRepresentation) && !unlink(other.fileSystemRepresentation) && !rmdir(folder));
        close(peer);
        puts("Private Finder file promise protocol passed");
        return 0;
    }
}
