#import <objc/message.h>
#import <objc/runtime.h>

#import "CommentManager.h"
#import "FeedDataSourceAdapter.h"
#import "Localization.h"
#import "Tweak.h"

extern UIView *GNRSourceViewForSheet(id sheet);
extern id      GNRNodeForSourceView(UIView *sourceView);
extern id      GNREmptyFeedNode(void);

static void *GNRCommentStateKey   = &GNRCommentStateKey;
static void *GNRCommentActionsKey = &GNRCommentActionsKey;

@interface FeedDataSourceAdapter (GNRComments)
- (void)queueFilteredReload;
- (NSMutableDictionary *)metadataBySourcePath;
- (NSMutableDictionary *)sourceIdentityByPath;
- (NSMutableDictionary *)forcedBlockedMetadataBySourcePath;
- (NSMapTable *)nodeBySourcePath;
- (NSMapTable *)sourcePathByNode;
@end

@interface SettingsPageViewController : UIViewController
@end

@interface GNRCommentNodeState : NSObject
@property (nonatomic, weak) FeedDataSourceAdapter *adapter;
@property (nonatomic) BOOL                         finished;
@end

@implementation GNRCommentNodeState
@end

#pragma mark - Blocked comment list

@interface GNRCommentListViewController : UITableViewController
@end

@implementation GNRCommentListViewController

- (void)viewDidLoad
{
    [super viewDidLoad];
    self.title                            = LocalizedString(@"Blocked Comments");
    self.navigationItem.hidesBackButton   = YES;
    self.navigationItem.leftBarButtonItem =
        [[UIBarButtonItem alloc] initWithTitle:LocalizedString(@"Gonerino")
                                         style:UIBarButtonItemStylePlain
                                        target:self
                                        action:@selector(goBack)];
}

- (void)goBack
{
    [self.navigationController popViewControllerAnimated:YES];
}

- (NSInteger)tableView:(UITableView *)tableView numberOfRowsInSection:(NSInteger)section
{
    return (NSInteger) [CommentManager sharedInstance].blockedComments.count;
}

- (NSString *)tableView:(UITableView *)tableView titleForFooterInSection:(NSInteger)section
{
    return [CommentManager sharedInstance].blockedComments.count == 0
               ? LocalizedString(@"No blocked comments")
               : nil;
}

- (UITableViewCell *)tableView:(UITableView *)tableView
         cellForRowAtIndexPath:(NSIndexPath *)indexPath
{
    UITableViewCell *cell = [tableView dequeueReusableCellWithIdentifier:@"GNRComment"];
    if (!cell)
        cell = [[UITableViewCell alloc] initWithStyle:UITableViewCellStyleDefault
                                      reuseIdentifier:@"GNRComment"];
    NSDictionary *entry =
        [CommentManager sharedInstance].blockedComments[(NSUInteger) indexPath.row];
    NSString *label              = entry[@"label"];
    cell.textLabel.text          = label.length > 0 ? label : entry[@"id"];
    cell.textLabel.numberOfLines = 3;
    cell.selectionStyle          = UITableViewCellSelectionStyleNone;
    return cell;
}

- (void)tableView:(UITableView *)tableView
    commitEditingStyle:(UITableViewCellEditingStyle)editingStyle
     forRowAtIndexPath:(NSIndexPath *)indexPath
{
    if (editingStyle != UITableViewCellEditingStyleDelete)
        return;
    NSDictionary *entry =
        [CommentManager sharedInstance].blockedComments[(NSUInteger) indexPath.row];
    [[CommentManager sharedInstance] removeBlockedComment:entry[@"id"]];
    [tableView reloadData];
}

@end

#pragma mark - Helpers

static FeedDataSourceAdapter *GNRAdapterForView(UIView *sourceView)
{
    for (UIView *view = sourceView; view; view = view.superview)
    {
        if (![view isKindOfClass:[UICollectionView class]] ||
            ![view respondsToSelector:@selector(asyncDataSource)])
            continue;
        id dataSource = [(ASCollectionView *) view asyncDataSource];
        if ([FeedDataSourceAdapter isAdapter:dataSource])
            return dataSource;
    }
    return nil;
}

static void GNRReloadComments(FeedDataSourceAdapter *adapter)
{
    // メニューが閉じるのを待ってから更新する
    __weak FeedDataSourceAdapter *weakAdapter = adapter;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t) (0.3 * NSEC_PER_SEC)),
                   dispatch_get_main_queue(), ^{ [weakAdapter queueFilteredReload]; });
}

// この位置に残っている動画の情報を消し、コメントが動画として判定されるのを防ぐ
static void GNRForgetSourcePath(FeedDataSourceAdapter *adapter, NSIndexPath *indexPath)
{
    NSString *path = [NSString
        stringWithFormat:@"%ld:%ld", (long) indexPath.section, (long) indexPath.item];
    @synchronized(adapter)
    {
        id previousNode = [[adapter nodeBySourcePath] objectForKey:path];
        if (previousNode &&
            [[[adapter sourcePathByNode] objectForKey:previousNode] isEqual:path])
            [[adapter sourcePathByNode] removeObjectForKey:previousNode];
        [[adapter nodeBySourcePath] removeObjectForKey:path];
        [[adapter metadataBySourcePath] removeObjectForKey:path];
        [[adapter sourceIdentityByPath] removeObjectForKey:path];
        [[adapter forcedBlockedMetadataBySourcePath] removeObjectForKey:path];
    }
}

static void GNRInspectRenderedComment(id node, BOOL lastChance)
{
    GNRCommentNodeState *state = objc_getAssociatedObject(node, GNRCommentStateKey);
    if (!state || state.finished || !NSThread.isMainThread)
        return;
    GNRCommentInfo *info     = [CommentManager infoForNode:node rendered:YES];
    BOOL            resolved = info.kind == GNRCommentKindComment &&
                    (info.handle.length > 0 || info.channelID.length > 0);
    state.finished = resolved || lastChance;
    if (!resolved || !info.fingerprint ||
        ![[CommentManager sharedInstance] shouldHideComment:info])
        return;

    // 同じコメントで再読み込みを繰り返さない
    static NSMutableSet<NSNumber *> *reloaded;
    static dispatch_once_t           onceToken;
    dispatch_once(&onceToken, ^{ reloaded = [NSMutableSet set]; });
    if ([reloaded containsObject:info.fingerprint])
        return;
    [reloaded addObject:info.fingerprint];
    [state.adapter queueFilteredReload];
}

#pragma mark - Menu

static GNRCommentInfo *GNRCommentInfoForSource(UIView *sourceView, id entry)
{
    id              node = GNRNodeForSourceView(sourceView);
    GNRCommentInfo *info = node ? [CommentManager infoForNode:node rendered:YES] : nil;
    if (info.kind != GNRCommentKindComment && entry)
    {
        GNRCommentInfo *entryInfo = [CommentManager infoForNode:entry rendered:NO];
        if (entryInfo.kind == GNRCommentKindComment)
            info = entryInfo;
    }
    NSLog(@"[GNR-COMMENT] menu view=%@ node=%@ kind=%d id=%d reply=%d handle=%d channel=%d",
          NSStringFromClass([sourceView class]), NSStringFromClass([node class]), (int) info.kind,
          (int) (info.commentID.length > 0), (int) info.isReply, (int) (info.handle.length > 0),
          (int) (info.channelID.length > 0));
    return info.kind == GNRCommentKindComment ? info : nil;
}

static id GNRMakeAction(NSString *title, UIImage *icon, NSString *identifier, BOOL material,
                        dispatch_block_t handler)
{
    if (!material)
    {
        YTActionSheetAction *action = [%c(YTActionSheetAction) actionWithTitle:title
                                                                     iconImage:icon
                                                            secondaryIconImage:nil
                                                       accessibilityIdentifier:identifier
                                                                       handler:handler];
        action.shouldDismissOnAction = YES;
        return action;
    }

    Class actionClass = NSClassFromString(@"MDCActionSheetAction");
    SEL   initializer = NSSelectorFromString(@"initWithTitle:image:handler:");
    if (!actionClass || ![actionClass instancesRespondToSelector:initializer])
        return nil;
    void (^materialHandler)(id) = ^(__unused id sender) { handler(); };
    id action = ((id (*)(id, SEL, id, id, id)) objc_msgSend)([actionClass alloc], initializer,
                                                             title, icon, materialHandler);
    if ([action respondsToSelector:@selector(setAccessibilityIdentifier:)])
        [action setAccessibilityIdentifier:identifier];
    SEL dismissal = NSSelectorFromString(@"setShouldDismissOnAction:");
    if ([action respondsToSelector:dismissal])
        ((void (*)(id, SEL, BOOL)) objc_msgSend)(action, dismissal, YES);
    return action;
}

static NSString *GNRBlockCommentAuthor(GNRCommentInfo *info)
{
    NSInteger mode =
        [[NSUserDefaults standardUserDefaults] integerForKey:@"GonerinoChannelBlockMode"];
    BOOL                        hasID     = info.channelID.length > 0;
    BOOL                        hasHandle = info.handle.length > 0;
    NSMutableArray<NSString *> *entries   = [NSMutableArray array];
    if (hasID && (mode != 2 || !hasHandle))
        [entries addObject:info.channelID];
    if (hasHandle && (mode != 1 || !hasID))
        [entries addObject:info.handle];
    [[ChannelManager sharedInstance] addBlockedChannels:entries label:info.handle];
    return [NSString stringWithFormat:LocalizedString(@"Blocked %@"),
                                      hasHandle ? info.handle : info.channelID];
}

static NSArray *GNRBuildCommentActions(GNRCommentInfo *info, UIView *sourceView, BOOL material)
{
    __weak UIView                *weakView    = sourceView;
    __weak FeedDataSourceAdapter *weakAdapter = GNRAdapterForView(sourceView);
    NSMutableArray               *result      = [NSMutableArray array];

    if (info.handle.length > 0 || info.channelID.length > 0)
    {
        id action = GNRMakeAction(
            LocalizedString(@"Block channel"),
            [Util createBlockChannelIconWithSize:CGSizeMake(24.0, 24.0)],
            @"GonerinoCommentChannel", material, ^{
                NSString *message = GNRBlockCommentAuthor(info);
                GNRReloadComments(weakAdapter);
                [Util showToast:message fromView:weakView];
            });
        if (action)
            [result addObject:action];
    }

    NSString *key = [info blockKey];
    if (!info.isReply && key.length > 0)
    {
        NSString *label =
            [NSString stringWithFormat:@"%@ %@", info.handle ?: @"", info.text ?: @""];
        id action = GNRMakeAction(LocalizedString(@"Block this comment"),
                                  [UIImage systemImageNamed:@"text.bubble"],
                                  @"GonerinoBlockComment", material, ^{
                                      [[CommentManager sharedInstance] addBlockedComment:key
                                                                                   label:label];
                                      GNRReloadComments(weakAdapter);
                                      [Util showToast:LocalizedString(@"Blocked this comment")
                                             fromView:weakView];
                                  });
        if (action)
            [result addObject:action];
    }
    return result;
}

static BOOL GNRIsOwnAction(id action)
{
    if ([action respondsToSelector:@selector(accessibilityIdentifier)])
    {
        NSString *identifier = [action accessibilityIdentifier];
        if ([identifier isKindOfClass:[NSString class]] && [identifier hasPrefix:@"Gonerino"])
            return YES;
    }
    if (![action respondsToSelector:@selector(title)])
        return NO;
    NSString *title = [(YTActionSheetAction *) action title];
    return [title isEqual:LocalizedString(@"Block channel")] ||
           [title isEqual:LocalizedString(@"Block video")] ||
           [title isEqual:LocalizedString(@"Block this comment")];
}

// コメントのメニューなら、動画用の項目を外してコメント用の項目に入れ替える
static NSArray *GNRCommentActions(id sheet, UIView *sourceView, id entry, NSArray *actions,
                                  BOOL material)
{
    if (![actions isKindOfClass:[NSArray class]] || actions.count == 0)
        return actions;
    NSArray *commentActions = sheet ? objc_getAssociatedObject(sheet, GNRCommentActionsKey) : nil;
    if (!commentActions)
    {
        if (!sourceView && !entry)
            return actions;
        GNRCommentInfo *info = GNRCommentInfoForSource(sourceView, entry);
        commentActions       = info ? GNRBuildCommentActions(info, sourceView, material) : @[];
        if (sheet)
            objc_setAssociatedObject(sheet, GNRCommentActionsKey, commentActions,
                                     OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    }
    if (commentActions.count == 0)
        return actions;
    NSMutableArray *result = [commentActions mutableCopy];
    for (id action in actions)
    {
        if (!GNRIsOwnAction(action))
            [result addObject:action];
    }
    return result;
}

#pragma mark - Hooks

%group GNRComments

%hook FeedDataSourceAdapter

- (id)filteredNode:(id)node
    atSourceIndexPath:(NSIndexPath *)indexPath
           identifier:(NSString *)identifier
{
    GNRCommentInfo *info = node ? [CommentManager infoForNode:node rendered:NO] : nil;
    if (!info || info.kind == GNRCommentKindNotComment)
        return %orig;

    BOOL isComment = info.kind == GNRCommentKindComment;
    if (!isComment || (info.handle.length == 0 && info.channelID.length == 0))
    {
        // 投稿者がまだ分からないので、表示されるときにもう一度調べる
        GNRCommentNodeState *state = [GNRCommentNodeState new];
        state.adapter              = self;
        objc_setAssociatedObject(node, GNRCommentStateKey, state, OBJC_ASSOCIATION_RETAIN);
    }
    if (!isComment)
    {
        id result = %orig;
        if ([Util cachedFeedVideoMetadataForNode:node].videoID.length > 0)
            objc_setAssociatedObject(node, GNRCommentStateKey, nil, OBJC_ASSOCIATION_RETAIN);
        return result;
    }

    GNRForgetSourcePath(self, indexPath);
    if ([[CommentManager sharedInstance] shouldHideComment:info])
        return GNREmptyFeedNode() ?: node;
    return node;
}

%end

%hook ELMCellNode

- (void)didEnterDisplayState
{
    %orig;
    GNRInspectRenderedComment(self, NO);
}

- (void)didEnterVisibleState
{
    %orig;
    GNRInspectRenderedComment(self, YES);
}

%end

%hook YTDefaultSheetController

- (NSArray *)actions
{
    NSArray *actions = %orig;
    return GNRCommentActions(self, GNRSourceViewForSheet(self), nil, actions, NO);
}

%end

%hook YTActionSheetController

- (NSArray *)actions
{
    NSArray *actions = %orig;
    return GNRCommentActions(self, GNRSourceViewForSheet(self), nil, actions, NO);
}

%end

%hook MDCActionSheetController

- (NSArray *)actions
{
    NSArray *actions = %orig;
    return GNRCommentActions(self, GNRSourceViewForSheet(self), nil, actions, YES);
}

%end

%hook YTMenuController

- (NSArray *)actionsForRenderers:(id)renderers
                        fromView:(UIView *)view
                           entry:(id)entry
                  firstResponder:(id)firstResponder
{
    NSArray *actions = %orig;
    return GNRCommentActions(nil, view, entry, actions, NO);
}

- (NSArray *)actionsForRenderers:(id)renderers
                        fromView:(UIView *)view
                           entry:(id)entry
                  shouldLogItems:(BOOL)shouldLogItems
                  firstResponder:(id)firstResponder
{
    NSArray *actions = %orig;
    return GNRCommentActions(nil, view, entry, actions, NO);
}

%end

%hook SettingsPageViewController

- (NSInteger)tableView:(UITableView *)tableView numberOfRowsInSection:(NSInteger)section
{
    NSInteger rows = %orig;
    return section == 2 ? rows + 1 : rows;
}

- (NSString *)titleForRow:(NSIndexPath *)indexPath
{
    if (indexPath.section == 2 && indexPath.row == 3)
        return LocalizedString(@"Comments");
    return %orig;
}

- (NSString *)subtitleForRow:(NSIndexPath *)indexPath
{
    if (indexPath.section == 2 && indexPath.row == 3)
        return LocalizedCount(@"blocked comment", @"blocked comments",
                              [CommentManager sharedInstance].blockedComments.count);
    return %orig;
}

- (void)tableView:(UITableView *)tableView didSelectRowAtIndexPath:(NSIndexPath *)indexPath
{
    if (indexPath.section == 2 && indexPath.row == 3)
    {
        [tableView deselectRowAtIndexPath:indexPath animated:YES];
        GNRCommentListViewController *list =
            [[GNRCommentListViewController alloc] initWithStyle:UITableViewStyleInsetGrouped];
        [self.navigationController pushViewController:list animated:YES];
        return;
    }
    %orig;
}

- (NSDictionary *)settingsDictionary
{
    NSDictionary        *original = %orig;
    NSMutableDictionary *settings = [original mutableCopy];
    settings[@"blockedComments"]  = [CommentManager sharedInstance].blockedComments;
    return settings;
}

- (void)applyImportedSettings:(NSDictionary *)settings
{
    if ([settings[@"blockedComments"] isKindOfClass:[NSArray class]])
        [[CommentManager sharedInstance] setBlockedComments:settings[@"blockedComments"]];
    %orig;
}

%end

%end

%ctor
{
    // 起動を妨げず、Tweak.x の後に組み込むため、少し遅らせる
    dispatch_async(dispatch_get_main_queue(), ^{
        %init(GNRComments);
    });
}
