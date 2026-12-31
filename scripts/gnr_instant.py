from pathlib import Path
import os

MARK = "GNR-INSTANT-1"
ROOT = Path(".")
OUT = ROOT / "gnr-modified"
F = "FeedDataSourceAdapter.m"
HARNESS = "feed-data-source-adapter-harness.m"

files = {}
paths = {}
report = []

for name, folder in {F: "sources", HARNESS: "tests"}.items():
    found = list((ROOT / folder).rglob(name))
    if len(found) != 1:
        raise RuntimeError(f"{name}: expected one file, found {len(found)}")
    paths[name] = found[0]
    files[name] = found[0].read_text(encoding="utf-8")


def export_sources():
    OUT.mkdir(exist_ok=True)
    (OUT / F).write_text(files[F], encoding="utf-8")


if MARK in files[F]:
    export_sources()
    print("gnr_instant.py: already applied, skipped.")
    raise SystemExit(0)

if "gnrHideBlockedNodes" not in files[F]:
    raise RuntimeError("Run gnr_speed.py before gnr_instant.py")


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
# 項目数を変えない（GNR_STABLE_SINGLE_SECTIONS が True なら適用済み）
# ------------------------------------------------------------

OLD_SNAPSHOT = "if (hidden && !(GNRKeepItemPositions && sourceCount > 1))"

if OLD_SNAPSHOT in files[F]:
    replace(
        F,
        OLD_SNAPSHOT,
        "if (hidden && !GNRKeepItemPositions)",
        "Keep item counts stable in every section",
    )
    replace(
        F,
        '''    NSArray<NSNumber *> *counts;
    @synchronized(adapter)
    {
        counts = adapter.snapshot.sourceCounts;
    }
    return section < (NSInteger) counts.count && counts[(NSUInteger) section].integerValue > 1;''',
        '''    return YES;''',
        "Keep positions in single-item sections",
    )


# ------------------------------------------------------------
# 宣言と補助関数
# ------------------------------------------------------------

replace(
    F,
    '''- (BOOL)gnrHideBlockedNodes;''',
    '''- (BOOL)gnrHideBlockedNodes;
// GNR-INSTANT-1
- (BOOL)gnrCollapseBlockedItems;
- (void)gnrCollapseOrReloadFrom:(const char *)origin;
@property (copy) NSSet<NSString *> *gnrCollapsingPaths;
@property (nonatomic) BOOL          gnrCollapseQueued;''',
    "Declare in-place collapse methods",
)

replace(
    F,
    '''// 先に隠した項目が、別の動画やブロック解除後の表示に使われるときは元へ戻す''',
    '''static void GNRSetNodeAlpha(id node, CGFloat alpha)
{
    if ([node respondsToSelector:@selector(setAlpha:)])
        ((void (*)(id, SEL, CGFloat)) objc_msgSend)(node, @selector(setAlpha:), alpha);
}

// 先に隠した項目が、別の動画やブロック解除後の表示に使われるときは元へ戻す''',
    "Add a node alpha helper",
)

replace(
    F,
    '''        GNRLoadedNodeView(node).alpha = 1.0;''',
    '''        GNRSetNodeAlpha(node, 1.0);''',
    "Restore nodes whose view is not loaded",
)


# ------------------------------------------------------------
# 該当項目だけを差し替える
# ------------------------------------------------------------

replace(
    F,
    '''+ (void)preferencesDidChangeForMetadata:(FeedMetadataRecord *)metadata
{''',
    '''// ブロック対象の項目だけを高さ0のセルに差し替える。
// 一覧全体の再読み込みが必要なときだけ NO を返す
- (BOOL)gnrCollapseBlockedItems
{
    UICollectionView *collectionView = self.collectionView;
    id                collectionNode = [self collectionNodeObject];
    SEL               findSelector   = NSSelectorFromString(@"indexPathForNode:");
    SEL               reloadSelector = NSSelectorFromString(@"reloadItemsAtIndexPaths:");
    if (!NSThread.isMainThread || !collectionView ||
        ![collectionNode respondsToSelector:findSelector] ||
        ![collectionNode respondsToSelector:reloadSelector])
        return NO;

    NSMutableArray *nodes = [NSMutableArray array];
    @synchronized(self)
    {
        if (self.performingFilteredReload || self.reloadQueued)
            return NO;
        for (NSString *sourcePath in self.nodeBySourcePath)
        {
            id node = [self.nodeBySourcePath objectForKey:sourcePath];
            if (node)
                [nodes addObject:node];
        }
    }

    // 画面側と元データの件数がずれている間は、個別の差し替えをしない
    NSInteger sectionCount = [self sourceSectionCount];
    if ([collectionView numberOfSections] != sectionCount)
        return NO;

    NSIndexPath *firstVisible = [collectionView.indexPathsForVisibleItems
        sortedArrayUsingSelector:@selector(compare:)].firstObject;
    NSMutableArray<NSIndexPath *> *indexPaths      = [NSMutableArray array];
    NSMutableSet<NSString *>      *collapsingPaths = [NSMutableSet set];
    NSUInteger                     aboveCount      = 0;

    for (id node in nodes)
    {
        FeedMetadataRecord *metadata = [self metadataForNode:node];
        NSString           *identity = nil;
        @synchronized(self)
        {
            NSString *sourcePath = [self.sourcePathByNode objectForKey:node];
            if (sourcePath)
                identity = self.sourceIdentityByPath[sourcePath];
        }
        if (metadata.videoID.length == 0 && IsLikelyVideoIdentifier(identity))
            metadata = [[FeedMetadataRecord alloc] initWithVideoID:identity
                                                             title:metadata.title
                                                           channel:metadata.channel];
        if (![Util nodeContainsBlockedVideo:node metadata:metadata])
            continue;

        NSIndexPath *indexPath =
            ((id (*)(id, SEL, id)) objc_msgSend)(collectionNode, findSelector, node);
        if (!indexPath)
        {
            // 画面に出ているのに位置が分からなければ、従来の再読み込みに任せる
            if (GNRLoadedNodeView(node).window)
                return NO;
            continue;
        }
        if (indexPath.section >= sectionCount)
            return NO;
        NSInteger itemCount = [self sourceItemCountForSection:indexPath.section];
        if (indexPath.item >= itemCount ||
            [collectionView numberOfItemsInSection:indexPath.section] != itemCount)
            return NO;

        BOOL above =
            firstVisible && [indexPath compare:firstVisible] == NSOrderedAscending;
        NSString *key        = FeedSourcePathKey(indexPath);
        NSString *identifier = [self sourceIdentifierAtIndexPath:indexPath];
        @synchronized(self)
        {
            self.forcedBlockedMetadataBySourcePath[key] =
                metadata ?: [[FeedMetadataRecord alloc] initWithVideoID:nil
                                                                  title:nil
                                                                channel:nil];
            StoreSourceIdentity(self.sourceIdentityByPath, key, identifier);
            if (!above)
            {
                // これから捨てるセルの情報が、新しいセルに影響しないようにする
                NSString *oldPath = [self.sourcePathByNode objectForKey:node];
                [self.sourcePathByNode removeObjectForKey:node];
                if (oldPath && [self.nodeBySourcePath objectForKey:oldPath] == node)
                    [self.nodeBySourcePath removeObjectForKey:oldPath];
            }
        }

        if (above)
        {
            // 画面より上を詰めると表示位置がずれるので、見えなくするだけにする
            objc_setAssociatedObject(node, GNRHiddenNodeKey, @YES, OBJC_ASSOCIATION_RETAIN);
            GNRSetNodeAlpha(node, 0.0);
            aboveCount++;
            continue;
        }
        [indexPaths addObject:indexPath];
        [collapsingPaths addObject:key];
    }

    if (indexPaths.count > 0)
    {
        self.gnrCollapsingPaths = collapsingPaths;
        [UIView performWithoutAnimation:^{
            ((void (*)(id, SEL, id)) objc_msgSend)(collectionNode, reloadSelector, indexPaths);
        }];
        self.gnrCollapsingPaths = nil;
    }
    NSLog(@"[GNR-COLLAPSE] items=%lu above=%lu", (unsigned long) indexPaths.count,
          (unsigned long) aboveCount);
    return YES;
}

// 後からブロック対象と分かった項目を、短い間隔でまとめて差し替える
- (void)gnrCollapseOrReloadFrom:(const char *)origin
{
    @synchronized(self)
    {
        if (self.gnrCollapseQueued)
            return;
        self.gnrCollapseQueued = YES;
    }
    __weak FeedDataSourceAdapter *weakSelf = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t) (0.05 * NSEC_PER_SEC)),
                   dispatch_get_main_queue(), ^{
                       FeedDataSourceAdapter *adapter = weakSelf;
                       if (!adapter)
                           return;
                       @synchronized(adapter)
                       {
                           adapter.gnrCollapseQueued = NO;
                       }
                       [adapter gnrHideBlockedNodes];
                       if (![adapter gnrCollapseBlockedItems])
                           [adapter gnrQueueReloadFrom:origin];
                   });
}

+ (void)preferencesDidChangeForMetadata:(FeedMetadataRecord *)metadata
{''',
    "Add in-place collapse",
)

replace(
    F,
    '''        // Do not erase previously hidden entries.
        // Normal filtering will evaluate the newly added rule.
        [adapter queueFilteredReload];''',
    '''        // 該当項目だけを差し替え、できないときだけ一覧全体を再読み込みする
        if (![adapter gnrCollapseBlockedItems])
            [adapter queueFilteredReload];''',
    "Collapse in place after a block action",
)

replace(
    F,
    '''                [adapter gnrHideBlockedNodes];
            [adapter queueFilteredReload];''',
    '''                [adapter gnrHideBlockedNodes];
            if (!metadata || ![adapter gnrCollapseBlockedItems])
                [adapter queueFilteredReload];''',
    "Collapse in place after a name-based block",
)

replace(
    F,
    '''                        if (reloadNeeded)
                            [self gnrQueueReloadFrom:__func__];''',
    '''                        if (reloadNeeded)
                            [self gnrCollapseOrReloadFrom:__func__];''',
    "Collapse items found while counting",
)

replace(
    F,
    '''    if ([self gnrNeedsLateReload:mergedMetadata
                        sourcePath:sourcePath])
        [self gnrQueueReloadFrom:__func__];''',
    '''    if ([self gnrNeedsLateReload:mergedMetadata
                        sourcePath:sourcePath])
        [self gnrCollapseOrReloadFrom:__func__];''',
    "Collapse items identified later",
    expected=2,
)

replace(
    F,
    '''    id model = ((id (*)(id, SEL, id, id)) objc_msgSend)(''',
    '''    // 差し替え中の項目では、元のセルを使い回させない
    if ([self.gnrCollapsingPaths containsObject:FeedSourcePathKey(sourceIndexPath)])
        return nil;
    id model = ((id (*)(id, SEL, id, id)) objc_msgSend)(''',
    "Do not reuse the blocked cell",
)


# ------------------------------------------------------------
# テストを新しい動作に合わせる
# ------------------------------------------------------------

replace(
    HARNESS,
    '''        // 1項目だけのセクション: 1回だけ再読み込みして抜き、位置を元に戻す''',
    '''        // 1項目だけのセクション: 同じく、項目数を変えず再読み込みもしない''',
    "Update the single-item description",
)

section(
    HARNESS,
    '''        Require(collectionNode.reloadCalls == 1,''',
    '''        Require(CGPointEqualToPoint([collectionView contentOffset]''',
    '''        Require(collectionNode.reloadCalls == 0, @"single-item section caused a reload");
        Require([adapter collectionNode:collectionNode numberOfItemsInSection:1] == 1,
                @"single-item section changed its item count");
''',
    "Update the single-item expectations",
)


# ------------------------------------------------------------
# すべて成功したときだけ書き込む
# ------------------------------------------------------------

for name, text in files.items():
    paths[name].write_text(text, encoding="utf-8")

export_sources()

report_text = "\n".join(report) + "\n"
(OUT / "changes-instant.txt").write_text(report_text, encoding="utf-8")

summary = os.environ.get("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("## Gonerino instant patch\n\n```text\n" + report_text + "```\n")

print("Gonerino instant patch completed.")
