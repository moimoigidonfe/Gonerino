from pathlib import Path
import os

ROOT = Path(".")
OUT = ROOT / "gnr-modified"
OUT.mkdir(exist_ok=True)

files = {}
paths = {}
report = []

for name in [
    "ChannelManager.m",
    "FeedDataSourceAdapter.m",
    "Tweak.x",
    "Util.m",
]:
    found = list((ROOT / "sources").rglob(name))

    if len(found) != 1:
        raise RuntimeError(
            f"{name}: expected one file, found {len(found)}"
        )

    paths[name] = found[0]
    files[name] = found[0].read_text(encoding="utf-8")


def replace(name, old, new, title, expected=1):
    text = files[name]
    count = text.count(old)

    if count != expected:
        raise RuntimeError(
            f"{title}: expected {expected} matches, found {count}"
        )

    cursor = 0

    for _ in range(expected):
        start = text.index(old, cursor)
        line = text.count("\n", 0, start) + 1
        last = line + old.rstrip("\n").count("\n")
        delta = new.count("\n") - old.count("\n")

        message = (
            f"{name} L{line}-L{last} "
            f"({delta:+d} lines): {title}"
        )

        print(message)
        report.append(message)

        text = text[:start] + new + text[start + len(old):]
        cursor = start + len(new)

    files[name] = text


def section(name, begin, end, new, title):
    text = files[name]

    if text.count(begin) != 1:
        raise RuntimeError(
            f"{title}: start marker is not unique"
        )

    start = text.index(begin)
    stop = text.index(end, start + len(begin))

    replace(name, text[start:stop], new, title)


# A: Channel registration notification

replace(
    "ChannelManager.m",
    '''    [[NSNotificationCenter defaultCenter]
        postNotificationName:FeedFilterStateDidChangeNotification
                      object:metadata];''',
    '''    NSDictionary *delta = nil;

    if (newNameKeys.count == 0 &&
        (newIDs.count > 0 || newHandles.count > 0))
    {
        delta = @{
            @"GNRAddedIDs" : [newIDs copy],
            @"GNRAddedHandles" : [newHandles copy]
        };
    }

    [[NSNotificationCenter defaultCenter]
        postNotificationName:FeedFilterStateDidChangeNotification
                      object:metadata
                    userInfo:delta];''',
    "Channel ID and handle delta notification"
)


# B: Adapter private declarations

replace(
    "FeedDataSourceAdapter.m",
    '''- (BOOL)filteringEnabledForAdapter;
@end''',
    '''- (BOOL)filteringEnabledForAdapter;
- (void)queueFilteredReload;
- (BOOL)gnrContainsAddedIDs:(NSSet *)ids
                    handles:(NSSet *)handles
                    videoID:(NSString *)videoID;
+ (void)gnrApplyAddedIDs:(NSSet *)ids
                 handles:(NSSet *)handles
                 videoID:(NSString *)videoID;
@end''',
    "Declare incremental feed update methods"
)


# C: Handle additions separately

replace(
    "FeedDataSourceAdapter.m",
    '''                    [self preferencesDidChangeForMetadata:metadata];''',
    '''                    NSSet *ids =
                        notification.userInfo[@"GNRAddedIDs"];

                    NSSet *handles =
                        notification.userInfo[@"GNRAddedHandles"];

                    BOOL channelAddition =
                        [ids isKindOfClass:[NSSet class]] ||
                        [handles isKindOfClass:[NSSet class]];

                    BOOL videoAddition =
                        metadata.videoID.length > 0 &&
                        metadata.channel.length == 0 &&
                        metadata.title.length == 0;

                    if (channelAddition || videoAddition)
                    {
                        NSString *videoID = [metadata.videoID copy];

                        dispatch_async(dispatch_get_main_queue(), ^{
                            [self gnrApplyAddedIDs:ids ?: [NSSet set]
                                          handles:handles ?: [NSSet set]
                                          videoID:videoID];
                        });

                        return;
                    }

                    [self preferencesDidChangeForMetadata:metadata];''',
    "Avoid synchronous scans on block actions"
)


# D: Incremental adapter processing

replace(
    "FeedDataSourceAdapter.m",
    '''+ (void)preferencesDidChangeForMetadata:(FeedMetadataRecord *)metadata
{''',
    '''- (BOOL)gnrContainsAddedIDs:(NSSet *)ids
                    handles:(NSSet *)handles
                    videoID:(NSString *)videoID
{
    NSDictionary *pathRecords;
    NSDictionary *identifiers;

    @synchronized(self)
    {
        pathRecords = [self.metadataBySourcePath copy];
        identifiers = [self.sourceIdentityByPath copy];
    }

    // Inspect current source paths instead of historical cache entries.
    for (NSString *path in pathRecords)
    {
        FeedMetadataRecord *record = pathRecords[path];

        NSString *candidateID = record.videoID;

        if (candidateID.length == 0)
        {
            NSString *identifier = identifiers[path];

            if (IsLikelyVideoIdentifier(identifier))
                candidateID = identifier;
        }

        if (videoID.length > 0)
        {
            if ([candidateID isEqualToString:videoID])
                return YES;

            continue;
        }

        if (handles.count > 0 &&
            [record.channel hasPrefix:@"@"] &&
            [handles containsObject:record.channel.lowercaseString])
            return YES;

        if (candidateID.length == 0)
            continue;

        NSDictionary *identity =
            [Util channelIdentityForVideoID:candidateID];

        NSString *channelID = identity[@"channelId"];
        NSString *handle = identity[@"handle"];

        if (channelID.length > 0 &&
            [ids containsObject:channelID])
            return YES;

        if (handle.length > 0 &&
            [handles containsObject:handle.lowercaseString])
            return YES;
    }

    // A source may have an ID before its metadata is available.
    for (NSString *path in identifiers)
    {
        if (pathRecords[path])
            continue;

        NSString *candidateID = identifiers[path];

        if (!IsLikelyVideoIdentifier(candidateID))
            continue;

        if (videoID.length > 0)
        {
            if ([candidateID isEqualToString:videoID])
                return YES;

            continue;
        }

        NSDictionary *identity =
            [Util channelIdentityForVideoID:candidateID];

        NSString *channelID = identity[@"channelId"];
        NSString *handle = identity[@"handle"];

        if (channelID.length > 0 &&
            [ids containsObject:channelID])
            return YES;

        if (handle.length > 0 &&
            [handles containsObject:handle.lowercaseString])
            return YES;
    }

    return NO;
}

+ (void)gnrApplyAddedIDs:(NSSet *)ids
                 handles:(NSSet *)handles
                 videoID:(NSString *)videoID
{
    if (![Util filteringEnabled])
        return;

    // Ignore obsolete queued notifications after an unblock.
    if (videoID.length > 0 &&
        ![VideoManager.sharedInstance isVideoBlocked:videoID])
        return;

    CFAbsoluteTime started = CFAbsoluteTimeGetCurrent();

    NSArray<FeedDataSourceAdapter *> *adapters;

    @synchronized(FeedAdapters())
    {
        adapters = FeedAdapters().allObjects;
    }

    NSUInteger generation = AdvanceFeedPreferencesGeneration();
    NSUInteger matched = 0;

    for (FeedDataSourceAdapter *adapter in adapters)
    {
        if (!adapter.collectionView)
            continue;

        BOOL contains =
            [adapter gnrContainsAddedIDs:ids
                                 handles:handles
                                 videoID:videoID];

        if (!contains)
            continue;

        @synchronized(adapter)
        {
            adapter.generation = generation;
        }

        // Do not erase previously hidden entries.
        // Normal filtering will evaluate the newly added rule.
        [adapter queueFilteredReload];
        matched++;
    }

    NSLog(@"[GNR-PERF] delta adapters=%lu/%lu scan=%.2fms",
          (unsigned long)matched,
          (unsigned long)adapters.count,
          (CFAbsoluteTimeGetCurrent() - started) * 1000.0);
}

+ (void)preferencesDidChangeForMetadata:(FeedMetadataRecord *)metadata
{''',
    "Reload only adapters containing matching videos"
)


# E: Never merge metadata belonging to different videos

replace(
    "FeedDataSourceAdapter.m",
    '''    if (!secondary || primary == secondary)
        return primary;''',
    '''    if (!secondary || primary == secondary)
        return primary;

    if (primary.videoID.length > 0 &&
        secondary.videoID.length > 0 &&
        ![primary.videoID isEqualToString:secondary.videoID])
        return primary;''',
    "Prevent metadata mixing across video IDs"
)


# F: Protect against missing source identifiers

replace(
    "FeedDataSourceAdapter.m",
    '''                    metadata = MergedFeedMetadata(metadata, cachedIdentifierMetadata[identifier]);
                    metadata = MergedFeedMetadata(
                        metadata, [Util cachedFeedVideoMetadataForVideoID:identifier]);''',
    '''                    if (identifier.length > 0)
                    {
                        metadata = MergedFeedMetadata(
                            metadata, cachedIdentifierMetadata[identifier]);

                        metadata = MergedFeedMetadata(
                            metadata,
                            [Util cachedFeedVideoMetadataForVideoID:identifier]);
                    }''',
    "Guard missing feed identifiers"
)


# G: Clear stale marks when a node is invalidated

replace(
    "FeedDataSourceAdapter.m",
    '''            [self.sourcePathByNode removeObjectForKey:node];
            [self.nodeBySourcePath removeObjectForKey:sourcePath];
            [self.metadataBySourcePath removeObjectForKey:sourcePath];
            [self.sourceIdentityByPath removeObjectForKey:sourcePath];''',
    '''            [self.sourcePathByNode removeObjectForKey:node];
            [self.nodeBySourcePath removeObjectForKey:sourcePath];
            [self.metadataBySourcePath removeObjectForKey:sourcePath];
            [self.sourceIdentityByPath removeObjectForKey:sourcePath];
            [self.forcedBlockedMetadataBySourcePath
                removeObjectForKey:sourcePath];''',
    "Remove stale hidden position on node invalidation"
)


# H: Remove the redundant channel-block notification

section(
    "Tweak.x",
    '''// 押した動画と、同じチャンネル名の動画をすぐ隠す''',
    '''    NSString *display = channelName.length''',
    '''    // ChannelManager already sent the change notification.
''',
    "Remove duplicate channel block notification"
)


# I: Support channel identities without display names

replace(
    "Tweak.x",
    '''static NSArray *MenuBlockingActions(NSDictionary *metadata, YTActionSheetAction *originalAction,
                                    UIView *sourceView)
{''',
    '''static BOOL GNRCanBlockChannel(NSDictionary *metadata)
{
    NSString *videoID = metadata[@"id"];

    if (![videoID isKindOfClass:[NSString class]] ||
        videoID.length == 0)
        return NO;

    NSString *channel = metadata[@"channel"];

    if ([channel isKindOfClass:[NSString class]] &&
        [ChannelManager normalizedEntryFromInput:channel].length > 0)
        return YES;

    NSDictionary *identity =
        [Util channelIdentityForVideoID:videoID];

    return [identity[@"channelId"] length] > 0 ||
           [identity[@"handle"] length] > 0;
}

static NSArray *MenuBlockingActions(NSDictionary *metadata, YTActionSheetAction *originalAction,
                                    UIView *sourceView)
{''',
    "Support channel ID and handle without display name"
)


# J: Video blocking requires only a video ID

replace(
    "Tweak.x",
    '''    if (![metadata[@"id"] isKindOfClass:[NSString class]] ||
        ![metadata[@"channel"] isKindOfClass:[NSString class]] || [metadata[@"id"] length] == 0 ||
        [metadata[@"channel"] length] == 0)
        return @[];''',
    '''    if (![metadata[@"id"] isKindOfClass:[NSString class]] ||
        [metadata[@"id"] length] == 0)
        return @[];

    BOOL canBlockChannel = GNRCanBlockChannel(metadata);''',
    "Allow video-only menu actions"
)


replace(
    "Tweak.x",
    '''    if (!blockChannelAction || !blockVideoAction)
        return @[];
    blockChannelAction.shouldDismissOnAction = YES;
    blockVideoAction.shouldDismissOnAction   = YES;
    return @[ blockChannelAction, blockVideoAction ];''',
    '''    if (!blockVideoAction)
        return @[];

    blockVideoAction.shouldDismissOnAction = YES;

    if (!canBlockChannel || !blockChannelAction)
        return @[ blockVideoAction ];

    blockChannelAction.shouldDismissOnAction = YES;
    return @[ blockChannelAction, blockVideoAction ];''',
    "Show only available menu operations"
)


# K: MDC menu support

replace(
    "Tweak.x",
    '''    if (![metadata[@"id"] isKindOfClass:[NSString class]] ||
        ![metadata[@"channel"] isKindOfClass:[NSString class]] ||
        [(NSString *) metadata[@"id"] length] == 0 ||
        [(NSString *) metadata[@"channel"] length] == 0)
        return normalizedActions;''',
    '''    if (![metadata[@"id"] isKindOfClass:[NSString class]] ||
        [(NSString *)metadata[@"id"] length] == 0)
        return normalizedActions;

    BOOL canBlockChannel = GNRCanBlockChannel(metadata);''',
    "Enable history video actions in MDC sheets"
)


replace(
    "Tweak.x",
    '''    NSArray *blockingActions = @[ blockChannelAction, blockVideoAction ];''',
    '''    NSArray *blockingActions =
        canBlockChannel
            ? @[ blockChannelAction, blockVideoAction ]
            : @[ blockVideoAction ];''',
    "Separate MDC channel and video menu conditions"
)


# L: ResolveActionVideoInfo support

replace(
    "Tweak.x",
    '''((requiresChannel && [cachedInfo[@"channel"] length] > 0) ||''',
    '''((requiresChannel && GNRCanBlockChannel(cachedInfo)) ||''',
    "Use cached channel identity in action resolution"
)


replace(
    "Tweak.x",
    '''((requiresChannel && [refreshedInfo[@"channel"] length] > 0) ||''',
    '''((requiresChannel && GNRCanBlockChannel(refreshedInfo)) ||''',
    "Use refreshed channel identity in action resolution"
)


# M: Standard YouTube action sheets

replace(
    "Tweak.x",
    '''        if ([capturedMetadata[@"id"] length] == 0 || [capturedMetadata[@"channel"] length] == 0)
        {
            return;
        }''',
    '''        if ([capturedMetadata[@"id"] length] == 0)
            return;

        BOOL canBlockChannel =
            GNRCanBlockChannel(capturedMetadata);''',
    "Enable standard sheet actions without channel name"
)


replace(
    "Tweak.x",
    '''                                        if (channel.length == 0)
                                        {''',
    '''                                        if (!GNRCanBlockChannel(info))
                                        {''',
    "Permit blocking with channel ID or handle"
)


replace(
    "Tweak.x",
    '''        objc_setAssociatedObject(sheet, ActionSheetBlockingActionsKey,
                                 @[ blockChannelAction, blockVideoAction ],
                                 OBJC_ASSOCIATION_RETAIN_NONATOMIC);''',
    '''        NSArray *availableActions =
            canBlockChannel
                ? @[ blockChannelAction, blockVideoAction ]
                : @[ blockVideoAction ];

        objc_setAssociatedObject(sheet, ActionSheetBlockingActionsKey,
                                 availableActions,
                                 OBJC_ASSOCIATION_RETAIN_NONATOMIC);''',
    "Separate standard sheet channel and video actions"
)


# N: Never write menu metadata into an unrelated parent node

section(
    "Tweak.x",
    '''static void RememberActionMetadata(NSDictionary *metadata, UIView *sourceView, id sourceNode)
{''',
    '''static BOOL GNRCanBlockChannel''',
    '''static void RememberActionMetadata(
    NSDictionary *metadata,
    UIView *sourceView,
    id sourceNode)
{
    NSString *videoID = metadata[@"id"];

    if (![videoID isKindOfClass:[NSString class]] ||
        videoID.length == 0)
        return;

    FeedMetadataRecord *record =
        [[FeedMetadataRecord alloc]
            initWithVideoID:videoID
                      title:metadata[@"title"]
                    channel:metadata[@"channel"]];

    id shortsPlayer =
        ActionShortsPlayerForContext(nil, sourceView);

    if (shortsPlayer)
    {
        RememberShortsMetadataForPlayer(shortsPlayer, record);
        return;
    }

    if (!sourceNode)
        return;

    // Only enrich a node that already identifies this video.
    FeedMetadataRecord *known =
        [Util cachedFeedVideoMetadataForNode:sourceNode];

    NSString *knownID = known.videoID;

    if (knownID.length == 0)
        knownID = [Util feedVideoIDForObject:sourceNode];

    if (![knownID isEqualToString:videoID])
        return;

    if (known.title.length > 0 &&
        known.channel.length > 0)
        return;

    [Util rememberFeedVideoMetadata:record forNode:sourceNode];
    [FeedDataSourceAdapter rememberMetadata:record forNode:sourceNode];
}

''',
    "Prevent menu metadata from overwriting parent containers"
)


# O: Remove the duplicate unsafe metadata write

section(
    "Tweak.x",
    '''        if (capturedMetadata.count > 0)
        {
            FeedMetadataRecord *actionMetadata =''',
    '''        if (objc_getAssociatedObject(sheet, injectionKey))''',
    '''        if (capturedMetadata.count > 0)
        {
            RememberActionMetadata(
                capturedMetadata, sourceView, sourceNode);
        }

''',
    "Use the same guarded metadata storage for all sheets"
)


# P: Additional history video entry routes

replace(
    "Tweak.x",
    '''             @"data", @"item", @"content", @"video", @"videoDetails"
         ])''',
    '''             @"data", @"item", @"content", @"video", @"videoDetails",
             @"compactVideoRenderer", @"videoWithContextRenderer",
             @"historyVideoRenderer", @"watchEndpoint",
             @"navigationEndpoint", @"videoModel"
         ])''',
    "Add compact and history menu entry routes"
)


# Q: Avoid repeated parsing when the menu already has its fields

replace(
    "Tweak.x",
    '''    MergeCachedMetadataForObject(result, object);
    MergeModelMetadata(result, object);
    for (NSString *key in @[''',
    '''    MergeCachedMetadataForObject(result, object);

    if ([result[@"id"] length] > 0 &&
        [result[@"title"] length] > 0 &&
        [result[@"channel"] length] > 0 &&
        [Util channelIdentityForVideoID:result[@"id"]].count > 0)
        return;

    MergeModelMetadata(result, object);

    for (NSString *key in @[''',
    "Skip redundant menu model parsing"
)


# R: History model recognition

replace(
    "Util.m",
    '''        [className containsString:@"ytvideo"] || [className containsString:@"videomodel"] ||''',
    '''        [className containsString:@"ytvideo"] || [className containsString:@"videomodel"] ||
        [className containsString:@"compactvideo"] ||
        [className containsString:@"historyvideo"] ||
        [className containsString:@"videowithcontext"] ||
        [className containsString:@"videorenderer"] ||
        [className containsString:@"watchendpoint"] ||''',
    "Recognize individual history and compact video models"
)


replace(
    "Util.m",
    '''                 @"watchModel", @"reelModel", @"reelItem"
             ])''',
    '''                 @"watchModel", @"reelModel", @"reelItem",
                 @"compactVideoRenderer", @"videoWithContextRenderer",
                 @"historyVideoRenderer", @"watchEndpoint"
             ])''',
    "Recognize dictionary-based history videos"
)


# S: History model graph paths

replace(
    "Util.m",
    '''                             @"videoRenderer",
                             @"navigationEndpoint",''',
    '''                             @"videoRenderer",
                             @"compactVideoRenderer",
                             @"videoWithContextRenderer",
                             @"historyVideoRenderer",
                             @"navigationEndpoint",''',
    "Add history renderer extraction routes"
)


# T: Avoid combining different video IDs in Util.m

replace(
    "Util.m",
    '''    if (!stable)
        return current;

    return [[FeedMetadataRecord alloc]''',
    '''    if (!stable || current == stable)
        return current;

    if (current.videoID.length > 0 &&
        stable.videoID.length > 0 &&
        ![current.videoID isEqualToString:stable.videoID])
        return current;

    if (current.videoID.length > 0 &&
        current.title.length > 0 &&
        current.channel.length > 0)
        return current;

    return [[FeedMetadataRecord alloc]''',
    "Prevent unrelated stable metadata from being merged"
)


replace(
    "Util.m",
    '''    if (!second)
        return first;

    return [[FeedMetadataRecord alloc]''',
    '''    if (!second || first == second)
        return first;

    if (first.videoID.length > 0 &&
        second.videoID.length > 0 &&
        ![first.videoID isEqualToString:second.videoID])
        return first;

    if (first.videoID.length > 0 &&
        first.title.length > 0 &&
        first.channel.length > 0)
        return first;

    return [[FeedMetadataRecord alloc]''',
    "Reuse complete metadata records"
)


# U: Reduce unnecessary cache allocations

replace(
    "Util.m",
    '''[records removeObjectForKey:records.allKeys.firstObject];''',
    '''[records removeObjectForKey:records.keyEnumerator.nextObject];''',
    "Avoid allocating complete key arrays",
    expected=2
)


# V: Log history menu information without recording video names

replace(
    "Tweak.x",
    '''    MergeCachedMenuContextMetadata(metadata, renderers, entry);
    RememberActionMetadata(metadata, sourceView, sourceNode);''',
    '''    MergeCachedMenuContextMetadata(metadata, renderers, entry);

    NSLog(@"[GNR-MENU] entry=%@ node=%@ view=%@ id=%d channel=%d identity=%d",
          NSStringFromClass([entry class]),
          NSStringFromClass([sourceNode class]),
          NSStringFromClass([sourceView class]),
          (int)([metadata[@"id"] length] > 0),
          (int)([metadata[@"channel"] length] > 0),
          (int)([Util channelIdentityForVideoID:metadata[@"id"]].count > 0));

    RememberActionMetadata(metadata, sourceView, sourceNode);''',
    "Add menu metadata diagnostics"
)


replace(
    "Tweak.x",
    '''        NSDictionary *capturedMetadata = CachedActionVideoInfo(sheet, sourceView, sourceNode);''',
    '''        NSDictionary *capturedMetadata = CachedActionVideoInfo(sheet, sourceView, sourceNode);

        NSLog(@"[GNR-SHEET] sheet=%@ node=%@ id=%d channel=%d",
              NSStringFromClass([sheet class]),
              NSStringFromClass([sourceNode class]),
              (int)([capturedMetadata[@"id"] length] > 0),
              (int)([capturedMetadata[@"channel"] length] > 0));''',
    "Add sheet diagnostics"
)


# W: Measure the channel registration time

replace(
    "Tweak.x",
    '''static NSString *BlockChannelFromAction(NSString *videoID, NSString *channelName)
{''',
    '''static NSString *BlockChannelFromAction(NSString *videoID, NSString *channelName)
{
    CFAbsoluteTime gnrStarted = CFAbsoluteTimeGetCurrent();
''',
    "Start channel registration timer"
)


replace(
    "Tweak.x",
    '''    return [NSString stringWithFormat:@"%@ [%@]", blocked, kind];''',
    '''    NSLog(@"[GNR-PERF] channel registration=%.2fms",
          (CFAbsoluteTimeGetCurrent() - gnrStarted) * 1000.0);

    return [NSString stringWithFormat:@"%@ [%@]", blocked, kind];''',
    "Log channel registration duration"
)

# ============================================================
# X: Reduce unnecessary feed reloads and thumbnail flickering
# ============================================================

F = "FeedDataSourceAdapter.m"

# False: conservative mode
# True: preserve item positions in single-item sections too
GNR_STABLE_SINGLE_SECTIONS = False

# True: print actual filtered reload origins
GNR_RELOAD_DIAGNOSTICS = True


# X1: Declare reload helpers

replace(
    F,
    '''- (BOOL)filteringEnabledForAdapter;''',
    '''- (BOOL)filteringEnabledForAdapter;

- (BOOL)gnrNeedsLateReload:(FeedMetadataRecord *)metadata
                sourcePath:(NSString *)sourcePath;

- (void)gnrQueueReloadFrom:(const char *)origin;''',
    "Declare reload suppression helpers"
)


# X2: Do not request another reload for an already hidden video

replace(
    F,
    '''- (void)rememberMetadata:(FeedMetadataRecord *)metadata forNode:(id)node
{''',
    '''- (BOOL)gnrNeedsLateReload:(FeedMetadataRecord *)metadata
                sourcePath:(NSString *)sourcePath
{
    if (!metadata || sourcePath.length == 0)
        return NO;

    if (![self filteringEnabledForAdapter])
        return NO;

    @synchronized(self)
    {
        // A pending reload will evaluate the latest metadata.
        if (self.performingFilteredReload || self.reloadQueued)
            return NO;

        // Ignore metadata superseded by a newer update.
        FeedMetadataRecord *current =
            self.metadataBySourcePath[sourcePath];

        if (current != metadata)
            return NO;

        // This exact video has already been marked as hidden.
        FeedMetadataRecord *marked =
            self.forcedBlockedMetadataBySourcePath[sourcePath];

        if (marked.videoID.length > 0 &&
            metadata.videoID.length > 0 &&
            [marked.videoID isEqualToString:metadata.videoID])
            return NO;
    }

    // Preserve normal video, channel and word filtering.
    return [Util nodeContainsBlockedVideo:[NSNull null]
                                 metadata:metadata];
}

- (void)rememberMetadata:(FeedMetadataRecord *)metadata forNode:(id)node
{''',
    "Suppress duplicate reloads for hidden videos"
)


# X3: Apply the guarded reload check to node metadata

section(
    F,
    '''    if (!self.performingFilteredReload && [Util nodeContainsBlockedVideo:[NSNull null]''',
    '''
}

- (void)storeMetadata:''',
    '''    if ([self gnrNeedsLateReload:mergedMetadata
                        sourcePath:sourcePath])
        [self queueFilteredReload];''',
    "Avoid repeated reloads from node metadata updates"
)


# X4: Apply the same check to source-path metadata

replace(
    F,
    '''    BOOL blocked = [Util nodeContainsBlockedVideo:[NSNull null] metadata:mergedMetadata];
    if (!self.performingFilteredReload && blocked)
        [self queueFilteredReload];''',
    '''    if ([self gnrNeedsLateReload:mergedMetadata
                        sourcePath:sourcePath])
        [self queueFilteredReload];''',
    "Avoid repeated reloads from source metadata updates"
)


# X5: A node that has not been created does not need replacing

replace(
    F,
    '''                            reloadNeeded = !self.performingFilteredReload;''',
    '''                            id existingNode =
                                [self.nodeBySourcePath
                                    objectForKey:sourcePath];

                            reloadNeeded =
                                !self.performingFilteredReload &&
                                !self.reloadQueued &&
                                existingNode != nil;''',
    "Avoid reloads for nodes that have not been created"
)


# X6: Track the origin of automatic reload requests

replace(
    F,
    '''[self queueFilteredReload];''',
    '''[self gnrQueueReloadFrom:__func__];''',
    "Track automatic reload origins",
    expected=7
)


# X7: Keep the existing snapshot until the reload actually starts

section(
    F,
    '''- (void)queueFilteredReload
{''',
    '''        if (self.performingFilteredReload)''',
    '''- (void)queueFilteredReload
{
    [self gnrQueueReloadFrom:"Preference or block notification"];
}

- (void)gnrQueueReloadFrom:(const char *)origin
{
    if (!NSThread.isMainThread)
    {
        dispatch_async(dispatch_get_main_queue(), ^{
            [self gnrQueueReloadFrom:origin];
        });
        return;
    }

    @synchronized(self)
    {
        // Keep the current snapshot until execution.
        // It is invalidated when the actual reload begins.
''',
    "Prevent premature snapshot invalidation"
)


# X8: Skip forced layout when the scroll position is already stable

replace(
    F,
    '''            [reloadedView layoutIfNeeded];
            CGFloat top     = -reloadedView.adjustedContentInset.top;''',
    '''            CGFloat top     = -reloadedView.adjustedContentInset.top;''',
    "Avoid forcing layout on every reload completion"
)


replace(
    F,
    '''            if (savedOffset.y - top <= height || current - top >= 20.0)
                return;
            CGFloat maximum = MAX(top, reloadedView.contentSize.height +''',
    '''            if (savedOffset.y - top <= height || current - top >= 20.0)
                return;

            // Do not interfere with user scrolling.
            if (reloadedView.isTracking ||
                reloadedView.isDragging ||
                reloadedView.isDecelerating)
                return;

            [reloadedView layoutIfNeeded];

            top = -reloadedView.adjustedContentInset.top;
            height = reloadedView.bounds.size.height;

            if (reloadedView.contentOffset.y - top >= 20.0)
                return;

            CGFloat maximum = MAX(top, reloadedView.contentSize.height +''',
    "Restore scroll position only when genuinely needed"
)


# X9: Optional single-item section stabilization

if GNR_STABLE_SINGLE_SECTIONS:

    section(
        F,
        '''static BOOL GNRKeepsPositionInSection(''',
        '''static NSHashTable<FeedDataSourceAdapter *> *FeedAdapters(void)''',
        '''static BOOL GNRKeepsPositionInSection(
    FeedDataSourceAdapter *adapter,
    NSInteger section)
{
    return GNRKeepItemPositions &&
           adapter != nil &&
           section >= 0;
}

''',
        "Preserve positions in single-item sections"
    )

    replace(
        F,
        '''                    if (hidden && !(GNRKeepItemPositions && sourceCount > 1))
                        continue;''',
        '''                    if (hidden && !GNRKeepItemPositions)
                        continue;''',
        "Keep snapshot item counts stable"
    )


# X10: Log actual reload execution

if GNR_RELOAD_DIAGNOSTICS:

    replace(
        F,
        '''        NSUInteger reloadToken;
        @synchronized(self)''',
        '''        NSLog(@"[GNR-RELOAD] origin=%s view=%@ visible=%d "
              @"dragging=%d decelerating=%d offset=%.1f",
              origin ?: "unknown",
              NSStringFromClass([collectionView class]),
              (int)(collectionView.window != nil),
              (int)collectionView.isDragging,
              (int)collectionView.isDecelerating,
              collectionView.contentOffset.y);

        NSUInteger reloadToken;
        @synchronized(self)''',
        "Log actual filtered reload execution"
    )


print(
    "Gonerino anti-flicker patch enabled. "
    f"Stable single sections: {GNR_STABLE_SINGLE_SECTIONS}"
)

# Write only after every replacement succeeds.

for name, text in files.items():
    paths[name].write_text(text, encoding="utf-8")
    (OUT / name).write_text(text, encoding="utf-8")

report_text = "\n".join(report) + "\n"

(OUT / "changes.txt").write_text(
    report_text,
    encoding="utf-8"
)

summary = os.environ.get("GITHUB_STEP_SUMMARY")

if summary:
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("## Gonerino performance patch\n\n")
        handle.write("```text\n")
        handle.write(report_text)
        handle.write("```\n")

print("Gonerino performance patch completed.")
