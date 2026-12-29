#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

typedef NS_ENUM(NSInteger, GNRCommentKind) {
    GNRCommentKindUnknown = 0,
    GNRCommentKindNotComment,
    GNRCommentKindComment,
};

@interface GNRCommentInfo : NSObject
@property (nonatomic) GNRCommentKind                                        kind;
@property (nonatomic) BOOL                                                  isReply;
@property (nonatomic, copy, nullable) NSString                             *commentID;
@property (nonatomic, copy, nullable) NSString                             *channelID;
@property (nonatomic, copy, nullable) NSString                             *handle;
@property (nonatomic, copy, nullable) NSString                             *text;
@property (nonatomic, copy, nullable) NSDictionary<NSString *, NSString *> *idsByHandle;
@property (nonatomic, strong, nullable) NSNumber                           *fingerprint;
// ブロック登録に使うキー。コメントIDがなければ「ハンドル|本文」
- (nullable NSString *)blockKey;
@end

@interface CommentManager : NSObject

+ (instancetype)sharedInstance;
// rendered = YES のときは、画面に出ている文字も調べる（メインスレッドのみ）
+ (GNRCommentInfo *)infoForNode:(id)node rendered:(BOOL)rendered;

- (NSArray<NSDictionary<NSString *, NSString *> *> *)blockedComments;
- (void)addBlockedComment:(NSString *)key label:(nullable NSString *)label;
- (void)removeBlockedComment:(NSString *)key;
- (void)setBlockedComments:(NSArray *)comments;
- (BOOL)shouldHideComment:(nullable GNRCommentInfo *)info;

@end

NS_ASSUME_NONNULL_END
