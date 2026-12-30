from pathlib import Path
import os

MARK = "GNR-SPEED-1"
ROOT = Path(".")
OUT = ROOT / "gnr-modified"
NAMES = [
    "ChannelManager.m",
    "VideoManager.m",
    "FeedDataSourceAdapter.m",
    "Util.m",
]

files = {}
paths = {}
report = []

for name in NAMES:
    found = list((ROOT / "sources").rglob(name))
    if len(found) != 1:
        raise RuntimeError(f"{name}: expected one file, found {len(found)}")
    paths[name] = found[0]
    files[name] = found[0].read_text(encoding="utf-8")


def export_sources():
    OUT.mkdir(exist_ok=True)
    for name in NAMES:
        (OUT / name).write_text(files[name], encoding="utf-8")


if MARK in files["Util.m"]:
    export_sources()
    print("gnr_speed.py: already applied, skipped.")
    raise SystemExit(0)

if "GNRAddedIDs" not in files["ChannelManager.m"]:
    raise RuntimeError("Run gnr_fast.py before gnr_speed.py")


def replace(name, old, new, title):
    count = files[name].count(old)
    if count != 1:
        raise RuntimeError(f"{name}: {title}: expected 1 match, found {count}")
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
# ChannelManager.m / VideoManager.m: 保存を後に回す
# ------------------------------------------------------------

replace(
    "ChannelManager.m",
    '''    // 保存は一括登録全体で1回だけ
    if (entriesChanged || labelsChanged)
        [self saveBlockedChannels];

    if (!entriesChanged)
        return;''',
    '''    if (!entriesChanged)
    {
        if (labelsChanged)
            [self saveBlockedChannels];
        return;
    }''',
    "Do not save before hiding",
)

replace(
    "ChannelManager.m",
    '''                    userInfo:delta];''',
    '''                    userInfo:delta];

    // 保存は、スナックバーの表示と動画の非表示を済ませてから行う
    dispatch_async(dispatch_get_main_queue(), ^{ [self saveBlockedChannels]; });''',
    "Save after hiding",
)

section(
    "VideoManager.m",
    '''if (![self.blockedVideoIDLookup containsObject:videoId])''',
    '''- (void)removeBlockedVideo:(NSString *)videoId''',
    ''' BOOL added = ![self.blockedVideoIDLookup containsObject:videoId];
    if (added)
    {
        [self.blockedVideoArray addObject:videoInfo];
        NSMutableSet *lookup = [self.blockedVideoIDLookup mutableCopy];
        [lookup addObject:videoId];
        self.blockedVideoIDLookup = lookup.copy;
    }
    FeedMetadataRecord *metadata = [[FeedMetadataRecord alloc] initWithVideoID:videoId
                                                                         title:nil
                                                                       channel:nil];
    [[NSNotificationCenter defaultCenter] postNotificationName:FeedFilterStateDidChangeNotification
                                                        object:metadata];

    // 保存は、スナックバーの表示と動画の非表示を済ませてから行う
    if (added)
        dispatch_async(dispatch_get_main_queue(), ^{ [self saveBlockedVideos]; });
}

''',
    "Save after hiding",
)


# ------------------------------------------------------------
# Util.m: スナックバーをすぐに出す
# ------------------------------------------------------------

replace(
    "Util.m",
    '''#import <mach-o/loader.h>''',
    '''// GNR-SPEED-1
#import <mach-o/loader.h>
#import <objc/message.h>''',
    "Import objc/message.h",
)

replace(
    "Util.m",
    '''    dispatch_async(dispatch_get_main_queue(), ^{
        UIWindow *window = view.window;''',
    '''    void (^present)(void) = ^{
        UIWindow *window = view.window;''',
    "Prepare the toast without waiting",
)

replace(
    "Util.m",
    '''        [UIView animateWithDuration:0.18
            animations:^{ toast.alpha = 1.0; }''',
    '''        [UIView animateWithDuration:0.08
            animations:^{ toast.alpha = 1.0; }''',
    "Shorten the toast fade",
)

replace(
    "Util.m",
    '''            }];
    });
}

+ (UIImage *)createBlockChannelIconWithSize:(CGSize)size''',
    '''            }];
        // 直後に重い処理が続いても、先に画面へ出す
        ((void (*)(id, SEL)) objc_msgSend)(NSClassFromString(@"CATransaction"),
                                           NSSelectorFromString(@"flush"));
    };
    if (NSThread.isMainThread)
        present();
    else
        dispatch_async(dispatch_get_main_queue(), present);
}

+ (UIImage *)createBlockChannelIconWithSize:(CGSize)size''',
    "Show the toast immediately",
)


# ------------------------------------------------------------
# FeedDataSourceAdapter.m: 再読み込みの前に隠す
# ------------------------------------------------------------

F = "FeedDataSourceAdapter.m"

replace(
    F,
    '''+ (void)gnrApplyAddedIDs:(NSSet *)ids
                 handles:(NSSet *)handles
                 videoID:(NSString *)videoID;''',
    '''+ (void)gnrApplyAddedIDs:(NSSet *)ids
                 handles:(NSSet *)handles
                 videoID:(NSString *)videoID;
- (BOOL)gnrHideBlockedNodes;''',
    "Declare the instant hide method",
)

replace(
    F,
    '''static NSHashTable<FeedDataSourceAdapter *> *FeedAdapters(void)''',
    '''static void *GNRHiddenNodeKey = &GNRHiddenNodeKey;

static UIView *GNRLoadedNodeView(id node)
{
    SEL loaded = NSSelectorFromString(@"isNodeLoaded");
    if (!NSThread.isMainThread || ![node respondsToSelector:loaded] ||
        ![node respondsToSelector:@selector(view)] ||
        !((BOOL (*)(id, SEL)) objc_msgSend)(node, loaded))
        return nil;
    id view = ((id (*)(id, SEL)) objc_msgSend)(node, @selector(view));
    return [view isKindOfClass:[UIView class]] ? view : nil;
}

// 先に隠した項目が、別の動画やブロック解除後の表示に使われるときは元へ戻す
static void GNRRestoreNodeView(id node)
{
    if (!node || !objc_getAssociatedObject(node, GNRHiddenNodeKey))
        return;
    void (^restore)(void) = ^{
        objc_setAssociatedObject(node, GNRHiddenNodeKey, nil, OBJC_ASSOCIATION_RETAIN);
        GNRLoadedNodeView(node).alpha = 1.0;
    };
    if (NSThread.isMainThread)
        restore();
    else
        dispatch_async(dispatch_get_main_queue(), restore);
}

static NSHashTable<FeedDataSourceAdapter *> *FeedAdapters(void)''',
    "Add hide and restore helpers",
)

replace(
    F,
    '''+ (void)preferencesDidChangeForMetadata:(FeedMetadataRecord *)metadata
{''',
    '''// 画面に出ているブロック対象を、一覧の再読み込みを待たずに隠す
- (BOOL)gnrHideBlockedNodes
{
    NSMutableArray *nodes = [NSMutableArray array];
    @synchronized(self)
    {
        for (NSString *sourcePath in self.nodeBySourcePath)
        {
            id node = [self.nodeBySourcePath objectForKey:sourcePath];
            if (node)
                [nodes addObject:node];
        }
    }

    BOOL found = NO;
    for (id node in nodes)
    {
        UIView *view = GNRLoadedNodeView(node);
        if (!view.window || view.alpha <= 0.0)
            continue;
        if (![Util nodeContainsBlockedVideo:node metadata:[self metadataForNode:node]])
            continue;
        objc_setAssociatedObject(node, GNRHiddenNodeKey, @YES, OBJC_ASSOCIATION_RETAIN);
        view.alpha = 0.0;
        found      = YES;
    }
    return found;
}

+ (void)preferencesDidChangeForMetadata:(FeedMetadataRecord *)metadata
{''',
    "Add the instant hide method",
)

replace(
    F,
    '''        if (!contains)
            continue;''',
    '''        if ([adapter gnrHideBlockedNodes])
            contains = YES;

        if (!contains)
            continue;''',
    "Hide matching videos before reloading",
)

replace(
    F,
    '''          (CFAbsoluteTimeGetCurrent() - started) * 1000.0);''',
    '''          (CFAbsoluteTimeGetCurrent() - started) * 1000.0);

    // 隠した結果を、重い再読み込みより先に画面へ反映する
    if (matched > 0)
        ((void (*)(id, SEL)) objc_msgSend)(NSClassFromString(@"CATransaction"),
                                           NSSelectorFromString(@"flush"));''',
    "Draw the hidden state before reloading",
)

replace(
    F,
    '''            [adapter markMetadataAsBlocked:metadata];''',
    '''            [adapter markMetadataAsBlocked:metadata];
            if (metadata)
                [adapter gnrHideBlockedNodes];''',
    "Hide immediately for name-based blocks",
)

replace(
    F,
    '''+ (void)invalidateMetadataForNode:(id)node
{
    if (!node)
        return;''',
    '''+ (void)invalidateMetadataForNode:(id)node
{
    if (!node)
        return;
    GNRRestoreNodeView(node);''',
    "Restore a node that receives another video",
)

replace(
    F,
    '''    if (!filteringEnabled)
        return node;''',
    '''    if (!filteringEnabled)
    {
        GNRRestoreNodeView(node);
        return node;
    }''',
    "Restore nodes when filtering is disabled",
)

replace(
    F,
    '''    return node;
}

- (FeedNodeBlock)filteredBlock:''',
    '''    GNRRestoreNodeView(node);
    return node;
}

- (FeedNodeBlock)filteredBlock:''',
    "Restore nodes that are no longer blocked",
)


# ------------------------------------------------------------
# すべて成功したときだけ書き込む
# ------------------------------------------------------------

for name, text in files.items():
    paths[name].write_text(text, encoding="utf-8")

export_sources()

report_text = "\n".join(report) + "\n"
(OUT / "changes-speed.txt").write_text(report_text, encoding="utf-8")

summary = os.environ.get("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("## Gonerino speed patch\n\n```text\n" + report_text + "```\n")

print("Gonerino speed patch completed.")
