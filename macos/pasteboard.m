#import <AppKit/AppKit.h>
#include <stdio.h>
#include <string.h>

enum { LIMIT = 65536 };

static NSString *plainText(NSData *bytes) {
    if (!bytes.length || bytes.length > LIMIT) return nil;
    const unsigned char *p = bytes.bytes;
    for (NSUInteger i = 0; i < bytes.length; ++i)
        if (p[i] == 127 || (p[i] < 32 && p[i] != '\t' && p[i] != '\n' && p[i] != '\r')) return nil;
    NSString *text = [[NSString alloc] initWithData:bytes encoding:NSUTF8StringEncoding];
    return [[text dataUsingEncoding:NSUTF8StringEncoding] isEqualToData:bytes] ? text : nil;
}

static NSData *readText(NSPasteboard *board) {
    NSInteger version = board.changeCount;
    NSArray<NSPasteboardItem *> *items = board.pasteboardItems;
    if (items.count != 1 || ![items.firstObject.types containsObject:NSPasteboardTypeString]) return nil;
    NSData *bytes = [items.firstObject dataForType:NSPasteboardTypeString];
    return plainText(bytes) && board.changeCount == version ? bytes : nil;
}

static BOOL writeText(NSPasteboard *board, NSData *bytes) {
    NSString *text = plainText(bytes);
    if (!text) return NO;
    NSPasteboardItem *item = [NSPasteboardItem new];
    if (![item setString:text forType:NSPasteboardTypeString]) return NO;
    [board clearContents];
    return [board writeObjects:@[item]];
}

static BOOL checkText(NSPasteboard *board) {
    NSData *sample = [@"Pond ⌘\n東京\tαβ" dataUsingEncoding:NSUTF8StringEncoding];
    if (!writeText(board,sample) || ![readText(board) isEqualToData:sample]) return NO;
    NSInteger version = board.changeCount;
    NSMutableData *large = [NSMutableData dataWithLength:LIMIT + 1];
    memset(large.mutableBytes,'x',large.length);
    for (NSData *bad in @[[NSData data],large,[NSData dataWithBytes:"x\0y" length:3],
                          [NSData dataWithBytes:"\xc0\xaf" length:2],[NSData dataWithBytes:"\x01" length:1]]) {
        if (writeText(board,bad) || board.changeCount != version ||
            ![readText(board) isEqualToData:sample]) return NO;
    }
    large.length = LIMIT;
    if (!writeText(board,large) || ![readText(board) isEqualToData:large]) return NO;
    NSPasteboardItem *other = [NSPasteboardItem new];
    if (![other setData:sample forType:NSPasteboardTypePNG]) return NO;
    [board clearContents];
    return [board writeObjects:@[other]] && !readText(board);
}

int main(int argc, char **argv) {
    if (argc != 2) return 64;
    @autoreleasepool {
        if (!strcmp(argv[1],"--test")) {
            NSPasteboard *board = [NSPasteboard pasteboardWithUniqueName];
            BOOL passed = checkText(board);
            [board releaseGlobally];
            if (passed) puts("Private pasteboard text checks passed");
            return passed ? 0 : 1;
        }
        if (!strcmp(argv[1],"--read")) {
            NSData *bytes = readText(NSPasteboard.generalPasteboard);
            if (!bytes || fwrite(bytes.bytes,1,bytes.length,stdout) != bytes.length) return 1;
            return fflush(stdout) ? 1 : 0;
        }
        if (!strcmp(argv[1],"--write")) {
            unsigned char buffer[LIMIT + 1];
            size_t count = fread(buffer,1,sizeof buffer,stdin);
            if (ferror(stdin) || !feof(stdin) || !count || count > LIMIT) return 1;
            NSData *bytes = [NSData dataWithBytes:buffer length:count];
            return writeText(NSPasteboard.generalPasteboard,bytes) ? 0 : 1;
        }
        return 64;
    }
}
