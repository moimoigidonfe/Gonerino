from pathlib import Path
import os

# False にすると、Shortsの自動スキップだけを無効にできる
SKIP_BLOCKED_SHORTS = True

MARK = "GNR-FIX-1"
ROOT = Path(".")
OUT = ROOT / "gnr-modified"

SOURCES = [
    "ChannelManager.m",
    "FeedDataSourceAdapter.m",
    "Tweak.x",
    "Util.m",
    "UpdateChecker.m",
]

TOOLS = "gonerino-tools.go"
HARNESS = "feed-data-source-adapter-harness.m"

targets = {name: "sources" for name in SOURCES}
targets[TOOLS] = "scripts"
targets[HARNESS] = "tests"

files = {}
paths = {}
report = []

for name, folder in targets.items():
    found = list((ROOT / folder).rglob(name))
    if len(found) != 1:
        raise RuntimeError(f"{name}: expected one file, found {len(found)}")
    paths[name] = found[0]
    files[name] = found[0].read_text(encoding="utf-8")


def export_sources():
    OUT.mkdir(exist_ok=True)
    for name in SOURCES:
        (OUT / name).write_text(files[name], encoding="utf-8")


if MARK in files["Tweak.x"]:
    export_sources()
    print("gnr_fix.py: already applied, skipped.")
    raise SystemExit(0)

if "GNRAddedIDs" not in files["ChannelManager.m"]:
    raise RuntimeError("Run gnr_fast.py before gnr_fix.py")


def replace(name, old, new, title, expected=1):
    count = files[name].count(old)
    if count != expected:
        raise RuntimeError(
            f"{name}: {title}: expected {expected} matches, found {count}"
        )
    files[name] = files[name].replace(old, new)
    message = f"{name}: {title}"
    print(message)
    report.append(message)


def section(name, begin, end, new, title):
    text = files[name]
    if text.count(begin) != 1:
        raise RuntimeError(f"{name}: {title}: start marker is not unique")
    start = text.index(begin)
    stop = text.index(end, start + len(begin))
    replace(name, text[start:stop], new, title)


# ------------------------------------------------------------
# ChannelManager.m
# ------------------------------------------------------------

replace(
    "ChannelManager.m",
    '''    return [[normalized
        componentsSeparatedByCharactersInSet:invalidCharacters]
            componentsJoinedByString:@""];''',
    '''    NSString *stripped = [[normalized
        componentsSeparatedByCharactersInSet:invalidCharacters]
            componentsJoinedByString:@""];

    // 記号や絵文字だけの名前は、そのまま照合する
    return stripped.length > 0 ? stripped : normalized;''',
    "Support symbol-only channel names",
)


# ------------------------------------------------------------
# FeedDataSourceAdapter.m
# ------------------------------------------------------------

F = "FeedDataSourceAdapter.m"

replace(
    F,
    '''                    BOOL alreadyMarked = forcedBlockedMetadata[sourcePath] != nil;
                    BOOL hidden = alreadyMarked ||
                                  [Util nodeContainsBlockedVideo:[NSNull null] metadata:metadata];''',
    '''                    BOOL alreadyMarked = forcedBlockedMetadata[sourcePath] != nil;
                    BOOL hidden = alreadyMarked ||
                                  [Util nodeContainsBlockedVideo:[NSNull null] metadata:metadata];
                    // 隠す前に、同じ位置に別の項目が来ていないか確認する
                    if (hidden && identifier.length > 0)
                    {
                        NSString *liveIdentifier = [self
                            sourceIdentifierAtIndexPath:
                                [NSIndexPath indexPathForItem:sourceItem
                                                    inSection:(NSInteger) section]];
                        if (liveIdentifier.length > 0 &&
                            ![liveIdentifier isEqualToString:identifier])
                        {
                            @synchronized(self)
                            {
                                [self.forcedBlockedMetadataBySourcePath
                                    removeObjectForKey:sourcePath];
                                [self.metadataBySourcePath removeObjectForKey:sourcePath];
                                [self.sourceIdentityByPath removeObjectForKey:sourcePath];
                            }
                            metadata =
                                IsLikelyVideoIdentifier(liveIdentifier)
                                    ? [Util cachedFeedVideoMetadataForVideoID:liveIdentifier]
                                    : nil;
                            alreadyMarked = NO;
                            hidden        = metadata != nil &&
                                     [Util nodeContainsBlockedVideo:[NSNull null]
                                                           metadata:metadata];
                        }
                    }''',
    "Verify identity before hiding an item",
)

replace(
    F,
    '''        BOOL markedHidden = NO;''',
    '''        FeedMetadataRecord *marked = nil;''',
    "Keep the hidden record for verification",
)

replace(
    F,
    '''            markedHidden = self.forcedBlockedMetadataBySourcePath[sourcePath] != nil;
        }
        // ブロック対象と判定済みの位置は、高さ0のセルを返す
        if (markedHidden)
            return EmptyFeedNode() ?: node;''',
    '''            marked = self.forcedBlockedMetadataBySourcePath[sourcePath];
        }
        // ブロック対象と判定済みの位置は、高さ0のセルを返す
        if (marked)
        {
            FeedMetadataRecord *actual = [Util feedVideoMetadataFromNode:node];
            BOOL replaced = marked.videoID.length > 0 && actual.videoID.length > 0 &&
                            ![marked.videoID isEqualToString:actual.videoID];
            if (!replaced)
                return EmptyFeedNode() ?: node;
            // 別の動画に入れ替わっていたので、古い記録を捨てて判定し直す
            @synchronized(self)
            {
                [self.forcedBlockedMetadataBySourcePath removeObjectForKey:sourcePath];
                [self.metadataBySourcePath removeObjectForKey:sourcePath];
            }
        }''',
    "Do not hide a different video at a stale position",
)

replace(
    F,
    '''        @try
        {
            id collectionNode = [self collectionNodeObject];''',
    '''        // 完了通知が来なくても、再読み込み中の状態を残さない
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t) (5.0 * NSEC_PER_SEC)),
                       dispatch_get_main_queue(), ^{
                           [weakSelf finishFilteredReloadWithToken:reloadToken];
                       });
        @try
        {
            id collectionNode = [self collectionNodeObject];''',
    "Add a reload completion timeout",
)


# ------------------------------------------------------------
# Tweak.x
# ------------------------------------------------------------

T = "Tweak.x"

replace(
    T,
    '''    if (!second)
        return first;
    NSString *videoID = first.videoID.length > 0 ? first.videoID : second.videoID;''',
    '''    if (!second)
        return first;
    // 別の動画の情報は混ぜない
    if (first.videoID.length > 0 && second.videoID.length > 0 &&
        ![first.videoID isEqualToString:second.videoID])
        return first;
    NSString *videoID = first.videoID.length > 0 ? first.videoID : second.videoID;''',
    "Never combine metadata of different Shorts",
)

helpers = '''// GNR-FIX-1
static const BOOL GNRSkipBlockedShorts = @SKIP@;

// 画面の中央に実際に表示されているShortsか（先読み中の動画を除外する）
static BOOL GNRShortsPlayerIsOnScreen(id player)
{
    if (!NSThread.isMainThread || ![player isKindOfClass:[UIViewController class]])
        return NO;
    UIView   *view   = ((UIViewController *) player).viewIfLoaded;
    UIWindow *window = view.window;
    if (!window || !IsActiveShortsPlayer(player))
        return NO;
    CGRect  frame  = [view convertRect:view.bounds toView:nil];
    CGPoint center = CGPointMake(CGRectGetMidX(window.bounds), CGRectGetMidY(window.bounds));
    return CGRectContainsPoint(frame, center);
}

static void GNRNoteShortsPlayer(id player)
{
    id current = CurrentShortsPlayer;
    if (!current || current == player || GNRShortsPlayerIsOnScreen(player))
        CurrentShortsPlayer = player;
}

static NSString *GNRShortsVideoID(id object)
{
    for (NSString *key in @[ @"videoId", @"videoID" ])
    {
        id        value = ExplicitObjectValue(object, key);
        NSString *videoID =
            [value isKindOfClass:[NSString class]] ? [Util videoIDFromString:value] : nil;
        if (videoID.length > 0)
            return videoID;
    }
    return nil;
}

static FeedMetadataRecord *GNRCurrentShortsMetadata(id player)
{
    id video = ExplicitObjectValue(player, @"currentVideo");
    id model = ExplicitObjectValue(player, @"model")
                   ?: ExplicitObjectValue(player, @"contentModel")
                   ?: ExplicitObjectValue(player, @"itemModel");
    FeedMetadataRecord *videoMetadata = [Util feedVideoMetadataFromModel:video];
    FeedMetadataRecord *modelMetadata = [Util feedVideoMetadataFromModel:model];
    NSString *videoID = GNRShortsVideoID(video) ?: GNRShortsVideoID(player);
    if (videoID.length == 0)
        videoID = videoMetadata.videoID;
    if (videoID.length == 0)
        videoID = modelMetadata.videoID;
    // どの動画か確定できないときは、誤スキップを避けるため何もしない
    if (videoID.length == 0)
        return nil;

    NSMutableArray<FeedMetadataRecord *> *candidates = [NSMutableArray array];
    if (videoMetadata)
        [candidates addObject:videoMetadata];
    if (modelMetadata)
        [candidates addObject:modelMetadata];
    FeedMetadataRecord *response = objc_getAssociatedObject(player, ShortsResponseMetadataKey);
    if (response)
        [candidates addObject:response];
    FeedMetadataRecord *cached = [Util cachedFeedVideoMetadataForVideoID:videoID];
    if (cached)
        [candidates addObject:cached];

    FeedMetadataRecord *result = [[FeedMetadataRecord alloc] initWithVideoID:videoID
                                                                       title:nil
                                                                     channel:nil];
    for (FeedMetadataRecord *candidate in candidates)
    {
        if ([candidate.videoID isEqualToString:videoID])
            result = CombinedShortsMetadata(result, candidate);
    }
    return result;
}

static void GNRScheduleBlockedShortSkip(id player)
{
    if (!GNRSkipBlockedShorts || !player || ![Util filteringEnabled])
        return;
    __weak id weakPlayer = player;
    dispatch_after(
        dispatch_time(DISPATCH_TIME_NOW, (int64_t) (0.3 * NSEC_PER_SEC)),
        dispatch_get_main_queue(), ^{
            id strongPlayer = weakPlayer;
            if (!GNRShortsPlayerIsOnScreen(strongPlayer))
                return;
            FeedMetadataRecord *metadata = GNRCurrentShortsMetadata(strongPlayer);
            if (metadata.videoID.length == 0 ||
                ![Util nodeContainsBlockedVideo:[NSNull null] metadata:metadata])
                return;
            static void *SkippedVideoKey = &SkippedVideoKey;
            NSString    *skippedVideoID  = objc_getAssociatedObject(strongPlayer, SkippedVideoKey);
            if ([skippedVideoID isEqualToString:metadata.videoID])
                return;
            BOOL advanced = AdvanceShortsPlayer(strongPlayer);
            NSLog(@"[GNR-SHORTS] blocked short, advanced=%d", (int) advanced);
            if (advanced)
                objc_setAssociatedObject(strongPlayer, SkippedVideoKey, metadata.videoID,
                                         OBJC_ASSOCIATION_COPY_NONATOMIC);
        });
}

static void SendToast(id object, NSString *message)
{'''.replace("@SKIP@", "YES" if SKIP_BLOCKED_SHORTS else "NO")

replace(
    T,
    '''static void SendToast(id object, NSString *message)
{''',
    helpers,
    "Add Shorts visibility and skip helpers",
)

replace(
    T,
    '''    NSString       *kind    = nil;''',
    '''    NSString       *kind    = nil;
    BOOL alreadyRegistered =
        (saveID || saveHandle)
            ? ((!saveID || [manager isChannelBlocked:channelID]) &&
               (!saveHandle || [manager isChannelBlocked:handle]))
            : [manager isChannelBlocked:channelName];''',
    "Detect channels that are already registered",
)

replace(
    T,
    '''    // ChannelManager already sent the change notification.
''',
    '''    // 新規登録の通知は ChannelManager が送る。登録済みのときだけ再判定を依頼する
    if (alreadyRegistered)
    {
        BOOL          usesIdentity = saveID || saveHandle;
        NSDictionary *delta        = nil;
        if (usesIdentity)
            delta = @{
                @"GNRAddedIDs" : saveID ? [NSSet setWithObject:channelID] : [NSSet set],
                @"GNRAddedHandles" : saveHandle ? [NSSet setWithObject:handle] : [NSSet set]
            };
        FeedMetadataRecord *hint =
            usesIdentity ? nil
                         : [[FeedMetadataRecord alloc] initWithVideoID:nil
                                                                 title:nil
                                                               channel:channelName];
        [[NSNotificationCenter defaultCenter]
            postNotificationName:FeedFilterStateDidChangeNotification
                          object:hint
                        userInfo:delta];
    }
''',
    "Refresh the feed for already registered channels",
)

replace(
    T,
    '''        CurrentShortsPlayer = result;''',
    '''        GNRNoteShortsPlayer(result);''',
    "Do not switch to a prefetched player on init",
    expected=2,
)

replace(
    T,
    '''    CurrentShortsPlayer                  = self;''',
    '''    GNRNoteShortsPlayer(self);''',
    "Do not switch to a prefetched player on response",
)

replace(
    T,
    '''- (id)shortsContentView
{
    CurrentShortsPlayer = self;''',
    '''- (id)shortsContentView
{
    GNRNoteShortsPlayer(self);''',
    "Guard shortsContentView",
)

replace(
    T,
    '''- (id)contentView
{
    CurrentShortsPlayer = self;''',
    '''- (id)contentView
{
    GNRNoteShortsPlayer(self);''',
    "Guard contentView",
)

replace(
    T,
    '''    CurrentShortsPlayer = self;
    %orig;
    CaptureCurrentShortsMetadata(self);
}''',
    '''    CurrentShortsPlayer = self;
    %orig;
    CaptureCurrentShortsMetadata(self);
    GNRScheduleBlockedShortSkip(self);
}''',
    "Skip blocked Shorts when they appear",
    expected=2,
)

replace(
    T,
    '''    %orig;
    CurrentShortsPlayer = self;
    CaptureCurrentShortsMetadata(self);
}''',
    '''    %orig;
    CurrentShortsPlayer = self;
    CaptureCurrentShortsMetadata(self);
    GNRScheduleBlockedShortSkip(self);
}''',
    "Skip blocked Shorts when the video changes",
)

replace(
    T,
    '''        RememberShortsMetadataForPlayer(self, metadata);
    }
    CaptureCurrentShortsMetadata(self);
}''',
    '''        RememberShortsMetadataForPlayer(self, metadata);
    }
    CaptureCurrentShortsMetadata(self);
    GNRScheduleBlockedShortSkip(self);
}''',
    "Skip blocked Shorts when details arrive",
)


# ------------------------------------------------------------
# Util.m
# ------------------------------------------------------------

replace(
    "Util.m",
    r'''@"(^|\\s)(@[A-Za-z0-9._-]{2,80})(?=\\s|$)"''',
    r'''@"(^|\\s)(@[\\p{L}\\p{M}\\p{N}._·-]{2,80})(?=\\s|$)"''',
    "Recognize non-Latin handles",
)

replace(
    "Util.m",
    '''    static NSRegularExpression *metricsRegex;''',
    r'''    // 日本語UIの再生回数や経過時間を、チャンネル名と誤認しない
    static NSRegularExpression *japaneseStatsRegex;
    static dispatch_once_t      japaneseOnceToken;
    dispatch_once(&japaneseOnceToken, ^{
        japaneseStatsRegex = [NSRegularExpression
            regularExpressionWithPattern:
                @"^[0-9][0-9.,]*\\s*[万億]?\\s*(回視聴|回再生|人が視聴中|人が待機中)|"
                @"^[0-9]+\\s*(秒|分|時間|日|週間|か月|ヶ月|カ月|年)前|"
                @"^チャンネル登録者数"
                                 options:0
                                   error:nil];
    });
    if ([japaneseStatsRegex firstMatchInString:candidate
                                       options:0
                                         range:NSMakeRange(0, candidate.length)] != nil)
        return NO;

    static NSRegularExpression *metricsRegex;''',
    "Reject Japanese statistics as channel names",
)


# ------------------------------------------------------------
# UpdateChecker.m
# ------------------------------------------------------------

U = "UpdateChecker.m"

replace(
    U,
    '''@interface GonerinoNotificationDelegate : NSObject <UNUserNotificationCenterDelegate>
@end

@implementation GonerinoNotificationDelegate
''',
    '''@interface GonerinoNotificationDelegate : NSObject <UNUserNotificationCenterDelegate>
@property (nonatomic, weak) id<UNUserNotificationCenterDelegate> originalDelegate;
@end

@implementation GonerinoNotificationDelegate

- (BOOL)isGonerinoNotification:(UNNotification *)notification
{
    return [notification.request.identifier hasPrefix:@"gonerino-update-"];
}

- (BOOL)respondsToSelector:(SEL)selector
{
    return [super respondsToSelector:selector] ||
           [self.originalDelegate respondsToSelector:selector];
}

- (id)forwardingTargetForSelector:(SEL)selector
{
    id original = self.originalDelegate;
    return [original respondsToSelector:selector] ? original
                                                  : [super forwardingTargetForSelector:selector];
}
''',
    "Keep YouTube's notification delegate",
)

replace(
    U,
    '''{
    completionHandler(UNNotificationPresentationOptionBanner |''',
    '''{
    if (![self isGonerinoNotification:notification])
    {
        id<UNUserNotificationCenterDelegate> original = self.originalDelegate;
        if ([original respondsToSelector:_cmd])
            [original userNotificationCenter:center
                     willPresentNotification:notification
                       withCompletionHandler:completionHandler];
        else
            completionHandler(UNNotificationPresentationOptionNone);
        return;
    }
    completionHandler(UNNotificationPresentationOptionBanner |''',
    "Forward YouTube notifications in the foreground",
)

replace(
    U,
    '''{
    NSString *URLString = response.notification.request.content.userInfo[@"url"];''',
    '''{
    if (![self isGonerinoNotification:response.notification])
    {
        id<UNUserNotificationCenterDelegate> original = self.originalDelegate;
        if ([original respondsToSelector:_cmd])
            [original userNotificationCenter:center
                didReceiveNotificationResponse:response
                         withCompletionHandler:completionHandler];
        else
            completionHandler();
        return;
    }
    NSString *URLString = response.notification.request.content.userInfo[@"url"];''',
    "Forward taps on YouTube notifications",
)

replace(
    U,
    '''            [UNUserNotificationCenter currentNotificationCenter].delegate =
                GonerinoNotificationDelegateInstance;''',
    '''            UNUserNotificationCenter *notificationCenter =
                [UNUserNotificationCenter currentNotificationCenter];
            GonerinoNotificationDelegateInstance.originalDelegate = notificationCenter.delegate;
            notificationCenter.delegate = GonerinoNotificationDelegateInstance;''',
    "Store the original delegate",
)


# ------------------------------------------------------------
# gonerino-tools.go
# ------------------------------------------------------------

replace(
    TOOLS,
    '\t\t"setContentOffset",\n',
    '',
    "Allow scroll restoration in the feed adapter",
)

replace(
    TOOLS,
    '\tif err := requireFileExcludes(root, "sources/Util.m", '
    '[]string{"subviews", "accessibilityElements"}); err != nil {',
    '\tfor _, relativePath := range []string{"sources/Util.m", "sources/Tweak.x"} {\n'
    '\t\tif err := requireFileExcludes(root, relativePath, '
    '[]string{"setContentOffset"}); err != nil {\n'
    '\t\t\treturn errors.New("scroll position is changed outside the feed adapter: " '
    '+ err.Error())\n'
    '\t\t}\n'
    '\t}\n'
    '\tif err := requireFileExcludes(root, "sources/Util.m", '
    '[]string{"subviews", "accessibilityElements"}); err != nil {',
    "Keep the scroll check for other sources",
)

replace(
    TOOLS,
    '\t\t\tif strings.HasSuffix(entry.Name(), ".py") || '
    'strings.HasSuffix(entry.Name(), ".sh") {',
    '\t\t\tif strings.HasPrefix(entry.Name(), "gnr_") {\n'
    '\t\t\t\tcontinue\n'
    '\t\t\t}\n'
    '\t\t\tif strings.HasSuffix(entry.Name(), ".py") || '
    'strings.HasSuffix(entry.Name(), ".sh") {',
    "Allow gnr_ patch scripts",
)


# ------------------------------------------------------------
# tests/feed-data-source-adapter-harness.m
# ------------------------------------------------------------

replace(
    HARNESS,
    '''#import "Util.h"''',
    '''#import "Util.h"
#import "VideoManager.h"''',
    "Import VideoManager",
)

replace(
    HARNESS,
    '''@implementation ASCellNode
@end''',
    '''@implementation ASCellNode
@end

@interface FakeScrollSurface : NSObject
@end

@implementation FakeScrollSurface

- (CGRect)bounds
{
    return CGRectMake(0.0, 0.0, 375.0, 667.0);
}

- (CGSize)contentSize
{
    return CGSizeMake(375.0, 5000.0);
}

- (UIEdgeInsets)adjustedContentInset
{
    return UIEdgeInsetsZero;
}

- (UIWindow *)window
{
    return nil;
}

- (BOOL)isTracking
{
    return NO;
}

- (BOOL)isDragging
{
    return NO;
}

- (BOOL)isDecelerating
{
    return NO;
}

- (void)layoutIfNeeded
{
}

- (void)setContentOffset:(CGPoint)contentOffset animated:(BOOL)animated
{
    [(UIScrollView *) (id) self setContentOffset:contentOffset];
}

@end''',
    "Add scroll view stubs",
)

replace(
    HARNESS,
    '''FakeCollectionView : NSObject''',
    '''FakeCollectionView : FakeScrollSurface''',
    "Use scroll stubs for the node-backed view",
)

replace(
    HARNESS,
    '''FakeDirectCollectionView : NSObject''',
    '''FakeDirectCollectionView : FakeScrollSurface''',
    "Use scroll stubs for the direct view",
)

replace(
    HARNESS,
    '''    self.reloadCalls += 1;''',
    '''    self.reloadCalls += 1;
    // 再読み込みで先頭へ戻される状況を再現する
    [(UIScrollView *) self.collectionView setContentOffset:CGPointZero];''',
    "Simulate a scroll reset",
)

replace(
    HARNESS,
    '''+ (FeedMetadataRecord *)feedVideoMetadataFromNode:(id)node
{''',
    '''+ (NSDictionary<NSString *, NSString *> *)channelIdentityForVideoID:(NSString *)videoID
{
    return nil;
}

+ (FeedMetadataRecord *)feedVideoMetadataFromNode:(id)node
{''',
    "Add a channel identity stub",
)

replace(
    HARNESS,
    '''@interface FeedDataSourceAdapter (HarnessPrivate)''',
    '''@implementation VideoManager

+ (instancetype)sharedInstance
{
    static VideoManager   *instance;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{ instance = [self new]; });
    return instance;
}

- (BOOL)isVideoBlocked:(NSString *)videoId
{
    return [BlockedIdentifiers() containsObject:videoId ?: @""];
}

@end

@interface FeedDataSourceAdapter (HarnessPrivate)''',
    "Add a VideoManager stub",
)

section(
    HARNESS,
    '''        PumpMainQueue();
        Require(CGPointEqualToPoint([collectionView contentOffset], CGPointMake(0.0, 780.0)),''',
    '''        FakeCollectionNode *pagedCollectionNode''',
    '''        PumpMainQueue();
        // 複数項目のセクション: 項目数を変えず、再読み込みもしない
        Require(collectionNode.reloadCalls == 0, @"multi-item section caused a reload");
        Require([adapter collectionNode:collectionNode numberOfItemsInSection:0] == 3,
                @"multi-item section changed its item count");
        Require([[adapter modelIdentifierForElementAtIndexPath:[NSIndexPath indexPathForItem:2
                                                                                   inSection:0]
                                                        inNode:collectionNode]
                    isEqualToString:third.identifier],
                @"multi-item section changed its index mapping");

        // 1項目だけのセクション: 1回だけ再読み込みして抜き、位置を元に戻す
        [BlockedIdentifiers() addObject:otherSection.identifier];
        id blockedSingleNode =
            [adapter collectionNode:collectionNode
                nodeForItemAtIndexPath:[NSIndexPath indexPathForItem:0 inSection:1]];
        Require([blockedSingleNode isKindOfClass:NSClassFromString(@"FeedEmptyCellNode")],
                @"single blocked node was not replaced");
        PumpMainQueue();
        Require(collectionNode.reloadCalls == 1, @"single-item section did not reload once");
        Require([adapter collectionNode:collectionNode numberOfItemsInSection:1] == 0,
                @"single blocked item remained in snapshot");
        Require([adapter indexPathForElementWithModelIdentifier:otherSection.identifier
                                                         inNode:collectionNode] == nil,
                @"single blocked item remained addressable");
        Require(CGPointEqualToPoint([collectionView contentOffset], CGPointMake(0.0, 780.0)),
                @"filtered reload did not preserve the feed position");

''',
    "Test the position-preserving behavior",
)

replace(
    HARNESS,
    '''        Require([pagedAdapter collectionNode:pagedCollectionNode numberOfItemsInSection:0] == 2,''',
    '''        Require([pagedAdapter collectionNode:pagedCollectionNode numberOfItemsInSection:0] == 3,''',
    "Update the paged item count",
)

section(
    HARNESS,
    '''        FeedNodeBlock nodeBlock = [adapter collectionNode:collectionNode''',
    '''        [adapter upstreamWillReload];''',
    '''        FeedNodeBlock nodeBlock =
            [adapter collectionNode:collectionNode
                nodeBlockForItemAtIndexPath:[NSIndexPath indexPathForItem:2 inSection:0]];
''',
    "Update the stale block index",
)

replace(
    HARNESS,
    '''numberOfItemsInSection:0] == 2,
                @"direct collection-view blocked snapshot");''',
    '''numberOfItemsInSection:0] == 3,
                @"direct collection-view blocked snapshot");''',
    "Update the direct item count",
)


# ------------------------------------------------------------
# すべて成功したときだけ書き込む
# ------------------------------------------------------------

for name, text in files.items():
    paths[name].write_text(text, encoding="utf-8")

export_sources()

report_text = "\n".join(report) + "\n"
(OUT / "changes-fix.txt").write_text(report_text, encoding="utf-8")

summary = os.environ.get("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("## Gonerino fix patch\n\n```text\n" + report_text + "```\n")

print("Gonerino fix patch completed.")
