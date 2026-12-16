#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <substrate.h>

// クラス自身が持つメソッドは、そのクラスだけを対象に差し替える（軽い）。
// 親クラスから継承しているメソッドなどは、従来どおりの方法で取り付ける。
static inline void GNRHookMessageEx(Class cls, SEL sel, IMP replacement, IMP *original)
{
    Method method    = (cls && sel) ? class_getInstanceMethod(cls, sel) : NULL;
    Method inherited = method ? class_getInstanceMethod(class_getSuperclass(cls), sel) : NULL;
    if (!method || !replacement || method == inherited)
    {
        MSHookMessageEx(cls, sel, replacement, original);
        return;
    }
    IMP current = method_getImplementation(method);
    if (original)
        *original = current;
    IMP previous = class_replaceMethod(cls, sel, replacement, method_getTypeEncoding(method));
    if (original && previous && previous != current)
        *original = previous;
}

#define MSHookMessageEx GNRHookMessageEx
