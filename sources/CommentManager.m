#import "CommentManager.h"

#import <objc/message.h>
#import <objc/runtime.h>
#import <string.h>

#import "ChannelManager.h"
#import "Util.h"

static NSString *const BlockedCommentsKey = @"GonerinoBlockedComments";

@implementation GNRCommentInfo

- (NSString *)blockKey
{
    if (self.commentID.length > 0)
        return self.commentID;
    if (self.handle.length > 0 && self.text.length > 0)
        return [NSString stringWithFormat:@"%@|%@", self.handle, self.text];
    return nil;
}

@end

#pragma mark - Reading values

static id ObjectValue(id object, NSString *key)
{
    if (!object)
        return nil;
    Class objectClass = object_getClass(object);
    SEL   selector    = NSSelectorFromString(key);
    if ([object respondsToSelector:selector])
    {
        Method      method     = class_getInstanceMethod(objectClass, selector);
        const char *returnType = method ? method_getTypeEncoding(method) : NULL;
        if (returnType && returnType[0] == '@')
        {
            @try
            {
                id value = ((id (*)(id, SEL)) objc_msgSend)(object, selector);
                if (value)
                    return value;
            }
            @catch (__unused NSException *exception)
            {
            }
        }
    }
    Ivar ivar =
        class_getInstanceVariable(objectClass, [@"_" stringByAppendingString:key].UTF8String);
    const char *ivarType = ivar ? ivar_getTypeEncoding(ivar) : NULL;
    return ivarType && ivarType[0] == '@' ? object_getIvar(object, ivar) : nil;
}

static NSString *StringValue(id value)
{
    if ([value isKindOfClass:[NSAttributedString class]])
        value = [(NSAttributedString *) value string];
    if (![value isKindOfClass:[NSString class]])
        return nil;
    static NSCharacterSet *trimmed;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        NSMutableCharacterSet *set =
            [[NSCharacterSet whitespaceAndNewlineCharacterSet] mutableCopy];
        [set formUnionWithCharacterSet:[NSCharacterSet controlCharacterSet]];
        trimmed = [set copy];
    });
    NSString *text = [(NSString *) value stringByTrimmingCharactersInSet:trimmed];
    return text.length > 0 ? text : nil;
}

static NSData *DataFromRenderer(id object)
{
    if (!object)
        return nil;
    NSString *className = NSStringFromClass([object class]).lowercaseString;
    if (![className containsString:@"elementrenderer"] &&
        ![className containsString:@"elemententry"])
        return nil;
    for (NSString *key in @[ @"data", @"elementData" ])
    {
        NSData *data = ObjectValue(object, key);
        if ([data isKindOfClass:[NSData class]] && data.length > 0)
            return data;
    }
    return nil;
}

static NSData *ElementData(id node)
{
    if (!node)
        return nil;
    NSData *direct = DataFromRenderer(node);
    if (direct)
        return direct;
    NSArray *owners = @[
        node, ObjectValue(node, @"controller") ?: [NSNull null],
        ObjectValue(node, @"parentResponder") ?: [NSNull null],
        ObjectValue(ObjectValue(node, @"context"), @"parentResponder") ?: [NSNull null]
    ];
    for (id owner in owners)
    {
        if (owner == [NSNull null])
            continue;
        for (NSString *key in @[ @"elementEntry", @"entry", @"renderer" ])
        {
            NSData *data = DataFromRenderer(ObjectValue(owner, key));
            if (data)
                return data;
        }
    }
    return nil;
}

#pragma mark - Parsing

static BOOL ContainsText(const uint8_t *bytes, NSUInteger length, const char *text)
{
    return memmem(bytes, length, text, strlen(text)) != NULL;
}

static BOOL IsIDByte(uint8_t byte)
{
    return (byte >= 'A' && byte <= 'Z') || (byte >= 'a' && byte <= 'z') ||
           (byte >= '0' && byte <= '9') || byte == '_' || byte == '-';
}

// 通常のコメントは26文字、返信は「親のID.22文字」の49文字
static NSString *CommentIDAtBytes(const uint8_t *bytes, NSUInteger length)
{
    if (length < 26 || bytes[0] != 'U' || bytes[1] != 'g' ||
        memcmp(bytes + 20, "AaABAg", 6) != 0)
        return nil;
    for (NSUInteger index = 0; index < 26; index++)
    {
        if (!IsIDByte(bytes[index]))
            return nil;
    }
    NSUInteger size = 26;
    if (length >= 49 && bytes[26] == '.')
    {
        NSUInteger cursor = 27;
        while (cursor < 49 && IsIDByte(bytes[cursor]))
            cursor++;
        if (cursor == 49)
            size = 49;
    }
    return [[NSString alloc] initWithBytes:bytes length:size encoding:NSASCIIStringEncoding];
}

static NSString *CommentIDFromEncodedKey(const uint8_t *bytes, NSUInteger length,
                                         NSUInteger characters)
{
    if (length < characters)
        return nil;
    NSString *text = [[NSString alloc] initWithBytes:bytes
                                              length:characters
                                            encoding:NSASCIIStringEncoding];
    if (!text)
        return nil;
    text = [text stringByReplacingOccurrencesOfString:@"-" withString:@"+"];
    text = [text stringByReplacingOccurrencesOfString:@"_" withString:@"/"];
    NSData *decoded = [[NSData alloc] initWithBase64EncodedString:text options:0];
    if (decoded.length < 28)
        return nil;
    return CommentIDAtBytes((const uint8_t *) decoded.bytes + 2, decoded.length - 2);
}

static NSString *CommentIDInBytes(const uint8_t *bytes, NSUInteger length)
{
    for (NSUInteger index = 0; index + 26 <= length; index++)
    {
        const uint8_t *current   = bytes + index;
        NSString      *commentID = nil;
        if (current[0] == 'U' && current[1] == 'g')
            commentID = CommentIDAtBytes(current, length - index);
        else if (memcmp(current, "EhpVZ", 5) == 0)
            commentID = CommentIDFromEncodedKey(current, length - index, 40);
        else if (memcmp(current, "EjFVZ", 5) == 0)
            commentID = CommentIDFromEncodedKey(current, length - index, 68);
        if (commentID)
            return commentID;
    }
    return nil;
}

// IDとハンドルは、すぐ隣に並んでいるときだけ同じ人とみなす
static void ReadAuthor(const uint8_t *bytes, NSUInteger length, GNRCommentInfo *info)
{
    NSMutableDictionary<NSString *, NSString *> *pairs = [NSMutableDictionary dictionary];
    NSMutableSet<NSString *>                    *ids   = [NSMutableSet set];
    NSString                                    *lastID;
    NSUInteger                                   lastIDEnd = 0;
    for (NSUInteger index = 1; index + 2 < length; index++)
    {
        if (bytes[index] == 'U' && bytes[index + 1] == 'C' && bytes[index - 1] == 24 &&
            index + 24 <= length)
        {
            BOOL valid = YES;
            for (NSUInteger offset = 2; offset < 24 && valid; offset++)
                valid = IsIDByte(bytes[index + offset]);
            if (!valid)
                continue;
            lastID = [[NSString alloc] initWithBytes:bytes + index
                                              length:24
                                            encoding:NSASCIIStringEncoding];
            lastIDEnd = index + 24;
            [ids addObject:lastID];
        }
        else if (bytes[index] == '@')
        {
            BOOL       isPath = index >= 2 && bytes[index - 1] == '/';
            NSUInteger start  = isPath ? index - 1 : index;
            NSUInteger size   = bytes[start - 1];
            if (size < 4 || size > 127 || start + size > length)
                continue;
            NSString *text   = [[NSString alloc] initWithBytes:bytes + start
                                                      length:size
                                                    encoding:NSUTF8StringEncoding];
            NSString *handle = text ? [ChannelManager normalizedHandle:text] : nil;
            if (handle.length == 0)
                continue;
            if (info.handle.length == 0)
                info.handle = handle;
            if (isPath && lastID && index - lastIDEnd <= 64 && !pairs[handle])
                pairs[handle] = lastID;
        }
    }
    info.idsByHandle = pairs;
    if (info.handle.length > 0)
        info.channelID = pairs[info.handle];
    else if (ids.count == 1)
        info.channelID = ids.anyObject;
}

static GNRCommentInfo *InfoFromData(NSData *data)
{
    const uint8_t  *bytes  = data.bytes;
    NSUInteger      length = MIN(data.length, (NSUInteger) 131072);
    GNRCommentInfo *info   = [GNRCommentInfo new];
    NSString       *commentID = CommentIDInBytes(bytes, length);
    if (!commentID && !ContainsText(bytes, length, "comment_thread") &&
        !ContainsText(bytes, length, "comment_cell"))
        return info;
    info.kind      = GNRCommentKindComment;
    info.commentID = commentID;
    info.isReply   = [commentID containsString:@"."];
    ReadAuthor(bytes, length, info);
    return info;
}

static NSNumber *Fingerprint(NSData *data)
{
    const uint8_t *bytes  = data.bytes;
    NSUInteger     length = data.length;
    uint64_t       hash   = 1469598103934665603ULL;
    for (NSUInteger index = 0; index < length; index++)
        hash = (hash ^ bytes[index]) * 1099511628211ULL;
    return @(hash);
}

static NSCache<NSNumber *, GNRCommentInfo *> *InfoCache(void)
{
    static NSCache        *cache;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        cache            = [NSCache new];
        cache.countLimit = 1024;
    });
    return cache;
}

#pragma mark - Rendered text

static void CollectRendered(id node, NSUInteger depth, NSMutableArray<NSString *> *labels,
                            NSMutableArray<NSString *> *bodies, BOOL *isComment,
                            NSUInteger *budget)
{
    if (!node || depth > 10 || *budget == 0)
        return;
    (*budget)--;
    NSString *identifier = StringValue(ObjectValue(node, @"accessibilityIdentifier"));
    if ([identifier containsString:@"comment_cell"] ||
        [identifier containsString:@"comment_thread"])
        *isComment = YES;
    NSString *body = StringValue(ObjectValue(node, @"attributedText"));
    if (body)
        [bodies addObject:body];
    NSString *label = body ?: StringValue(ObjectValue(node, @"accessibilityLabel"));
    if (label)
        [labels addObject:label];
    NSArray *children = ObjectValue(node, @"subnodes");
    if (![children isKindOfClass:[NSArray class]] || children.count == 0)
        children = ObjectValue(node, @"yogaChildren");
    if (![children isKindOfClass:[NSArray class]])
        return;
    for (id child in [children copy])
        CollectRendered(child, depth + 1, labels, bodies, isComment, budget);
}

static NSString *HandleFromLabels(NSArray<NSString *> *labels)
{
    NSMutableCharacterSet *separators =
        [[NSCharacterSet whitespaceAndNewlineCharacterSet] mutableCopy];
    [separators addCharactersInString:@"•"];
    for (NSString *label in labels)
    {
        if (![label hasPrefix:@"@"])
            continue;
        NSString *first  = [label componentsSeparatedByCharactersInSet:separators].firstObject;
        NSString *handle = [ChannelManager normalizedHandle:first];
        if (handle.length > 1)
            return handle;
    }
    return nil;
}

static NSString *LongestBody(NSArray<NSString *> *bodies)
{
    NSString *longest = nil;
    for (NSString *body in bodies)
    {
        if (![body hasPrefix:@"@"] && body.length > longest.length)
            longest = body;
    }
    if (longest.length <= 120)
        return longest;
    NSRange range = [longest rangeOfComposedCharacterSequencesForRange:NSMakeRange(0, 120)];
    return [longest substringWithRange:range];
}

#pragma mark - Manager

@interface CommentManager ()
@property (nonatomic, strong) NSMutableArray<NSDictionary<NSString *, NSString *> *> *entries;
@property (copy) NSSet<NSString *>                                                   *lookup;
@end

@implementation CommentManager

+ (instancetype)sharedInstance
{
    static CommentManager *instance;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{ instance = [self new]; });
    return instance;
}

- (instancetype)init
{
    self = [super init];
    if (self)
        [self loadEntries:[[NSUserDefaults standardUserDefaults] arrayForKey:BlockedCommentsKey]];
    return self;
}

+ (GNRCommentInfo *)infoForNode:(id)node rendered:(BOOL)rendered
{
    static GNRCommentInfo *notComment;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        notComment      = [GNRCommentInfo new];
        notComment.kind = GNRCommentKindNotComment;
    });

    NSData         *data = ElementData(node);
    GNRCommentInfo *info = nil;
    if (data.length > 0)
    {
        // 動画のサムネイルがある項目と、コメント欄への入口は対象外
        if (ContainsText(data.bytes, data.length, "i.ytimg.com/vi") ||
            ContainsText(data.bytes, data.length, "comments_entry_point"))
            return notComment;
        NSNumber *fingerprint = Fingerprint(data);
        info                  = [InfoCache() objectForKey:fingerprint];
        if (!info)
        {
            info             = InfoFromData(data);
            info.fingerprint = fingerprint;
            [InfoCache() setObject:info forKey:fingerprint];
        }
    }
    if (!info)
        info = [GNRCommentInfo new];
    if (!rendered || !NSThread.isMainThread)
        return info;

    NSMutableArray<NSString *> *labels    = [NSMutableArray array];
    NSMutableArray<NSString *> *bodies    = [NSMutableArray array];
    BOOL                        isComment = NO;
    NSUInteger                  budget    = 120;
    CollectRendered(node, 0, labels, bodies, &isComment, &budget);
    if (!isComment && info.kind != GNRCommentKindComment)
        return info;

    NSString       *handle = HandleFromLabels(labels);
    GNRCommentInfo *result = [GNRCommentInfo new];
    result.kind            = GNRCommentKindComment;
    result.commentID       = info.commentID;
    result.isReply         = info.isReply;
    result.idsByHandle     = info.idsByHandle;
    result.fingerprint     = info.fingerprint;
    result.handle          = handle ?: info.handle;
    result.channelID       = handle ? info.idsByHandle[handle] : info.channelID;
    result.text            = LongestBody(bodies) ?: info.text;
    if (result.fingerprint)
        [InfoCache() setObject:result forKey:result.fingerprint];
    return result;
}

- (void)loadEntries:(NSArray *)values
{
    NSMutableArray           *entries = [NSMutableArray array];
    NSMutableSet<NSString *> *lookup  = [NSMutableSet set];
    for (id value in values)
    {
        if (![value isKindOfClass:[NSDictionary class]])
            continue;
        NSString *key   = value[@"id"];
        NSString *label = value[@"label"];
        if (![key isKindOfClass:[NSString class]] || key.length == 0 || [lookup containsObject:key])
            continue;
        [lookup addObject:key];
        [entries addObject:@{
            @"id" : key,
            @"label" : [label isKindOfClass:[NSString class]] ? label : @""
        }];
    }
    self.entries = entries;
    self.lookup  = lookup;
}

- (void)save
{
    [[NSUserDefaults standardUserDefaults] setObject:[self.entries copy]
                                              forKey:BlockedCommentsKey];
}

- (NSArray<NSDictionary<NSString *, NSString *> *> *)blockedComments
{
    return [self.entries copy];
}

- (void)addBlockedComment:(NSString *)key label:(NSString *)label
{
    if (key.length == 0 || [self.lookup containsObject:key])
        return;
    [self.entries addObject:@{@"id" : key, @"label" : label ?: @""}];
    self.lookup = [self.lookup setByAddingObject:key];
    [self save];
}

- (void)removeBlockedComment:(NSString *)key
{
    NSPredicate *others =
        [NSPredicate predicateWithBlock:^BOOL(NSDictionary *entry, __unused NSDictionary *bindings) {
            return ![entry[@"id"] isEqualToString:key];
        }];
    [self loadEntries:[self.entries filteredArrayUsingPredicate:others]];
    [self save];
}

- (void)setBlockedComments:(NSArray *)comments
{
    [self loadEntries:comments];
    [self save];
}

- (BOOL)shouldHideComment:(GNRCommentInfo *)info
{
    // 返信は隠さない
    if (info.kind != GNRCommentKindComment || info.isReply || ![Util filteringEnabled])
        return NO;
    NSString *key = [info blockKey];
    if (key && [self.lookup containsObject:key])
        return YES;
    return [[ChannelManager sharedInstance] isChannelBlockedWithID:info.channelID
                                                            handle:info.handle
                                                              name:nil];
}

@end
