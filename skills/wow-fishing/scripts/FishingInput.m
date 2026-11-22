// macOS game input transport. Build with -fobjc-arc -framework Cocoa -framework IOKit.
#import <Cocoa/Cocoa.h>
#import <CoreGraphics/CoreGraphics.h>
#import <IOKit/hidsystem/IOHIDUserDevice.h>
#import <mach/mach_time.h>
#import <signal.h>
#import <unistd.h>

typedef struct {
    uint8_t axisX, axisY, hat, buttons;
} PadReport;

static PadReport reportFor(NSString *action) {
    // Centered axes. Hat 0 means up, 8 is neutral. HID button 3 is the west face button.
    return (PadReport){128, 128, [action isEqual:@"cast"] ? 0 : 8,
                       [action isEqual:@"reel"] ? 0x04 : 0};
}

static IOHIDUserDeviceRef createPad(void) {
    const uint8_t descriptor[] = {
        0x05,1, 0x09,5, 0xa1,1,                        // Generic Desktop / Game Pad
        0x09,0x30, 0x09,0x31, 0x15,0, 0x26,255,0,     // X and Y, 0..255
        0x75,8, 0x95,2, 0x81,2,
        0x09,0x39, 0x15,0, 0x25,7, 0x35,0, 0x46,59,1, // Hat, eight directions, degrees
        0x65,0x14, 0x75,4, 0x95,1, 0x81,0x42, 0x65,0,
        0x75,4, 0x95,1, 0x81,3,                       // Four padding bits
        0x05,9, 0x19,1, 0x29,8, 0x15,0, 0x25,1,        // Eight buttons
        0x75,1, 0x95,8, 0x81,2, 0xc0
    };
    NSDictionary *properties = @{@"Product": @"Fishing Gamepad", @"VendorID": @0xf055,
        @"ProductID": @1, @"ReportDescriptor": [NSData dataWithBytes:descriptor length:sizeof descriptor]};
    return IOHIDUserDeviceCreateWithProperties(kCFAllocatorDefault,
        (__bridge CFDictionaryRef)properties, IOHIDUserDeviceOptionsCreateOnActivate);
}

static BOOL sendPad(IOHIDUserDeviceRef pad, PadReport report) {
    return IOHIDUserDeviceHandleReportWithTimeStamp(pad, mach_absolute_time(),
        (const uint8_t *)&report, sizeof report) == kIOReturnSuccess;
}

static pid_t foregroundGame(void) {
    // Refresh AppKit activation notifications while this command-line worker reads stdin.
    CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.002, true);
    NSRunningApplication *app = NSWorkspace.sharedWorkspace.frontmostApplication;
    return [app.bundleIdentifier.lowercaseString isEqual:@"com.blizzard.worldofwarcraft"]
        ? app.processIdentifier : 0;
}

static BOOL tapKey(pid_t pid, CGKeyCode key) {
    CGEventRef down = CGEventCreateKeyboardEvent(NULL, key, true);
    CGEventRef up = CGEventCreateKeyboardEvent(NULL, key, false);
    if (down && up) {
        CGEventSetFlags(down, 0);
        CGEventSetFlags(up, 0);
        CGEventPostToPid(pid, down);
        usleep(60000);
        CGEventPostToPid(pid, up);
    }
    BOOL sent = down && up;
    if (down) CFRelease(down);
    if (up) CFRelease(up);
    return sent;
}

static double motionRate(CGPoint target) {
    // A 125 Hz report cadence is the baseline. Refresh rate caps visual updates.
    CGDirectDisplayID display;
    uint32_t count = 0;
    if (CGGetDisplaysWithPoint(target, 1, &display, &count) != kCGErrorSuccess || count == 0) return 60;
    CGDisplayModeRef mode = CGDisplayCopyDisplayMode(display);
    if (!mode) return 60;
    double refresh = CGDisplayModeGetRefreshRate(mode);
    CGDisplayModeRelease(mode);
    return refresh > 0 ? fmin(refresh, 125.0) : 60.0;
}

static CGPoint cursorPosition(void) {
    CGEventRef event = CGEventCreate(NULL);
    if (!event) return CGPointMake(NAN, NAN);
    CGPoint point = CGEventGetLocation(event);
    CFRelease(event);
    return point;
}

static double cursorStep(double error, double *velocity, double dt) {
    // Exact step of a critically damped spring, equivalent to PD feedback.
    const double response = 26.0;
    const double maxSpeed = 2400.0; // screen points per second
    double decay = exp(-response * dt);
    double damped = response * error - *velocity;
    double nextError = (error + damped * dt) * decay;
    *velocity = fmin(maxSpeed, (*velocity + response * damped * dt) * decay);
    return fmin(error, fmin(maxSpeed * dt, fmax(0.0, error - nextError)));
}

static BOOL moveCursor(pid_t pid, CGPoint target, unsigned *moves, double rate) {
    CGPoint expected = cursorPosition();
    double velocity = 0;
    mach_timebase_info_data_t timebase;
    mach_timebase_info(&timebase);
    double dt = 1 / rate;
    uint64_t period = (uint64_t)(dt * 1e9 * timebase.denom / timebase.numer);
    uint64_t next = mach_absolute_time();
    for (unsigned i = 0; i < ceil(2.2 * rate); i++) {
        if (foregroundGame() != pid) return NO;
        CGPoint current = cursorPosition();
        if (!isfinite(current.x) || !isfinite(current.y) ||
            hypot(current.x - expected.x, current.y - expected.y) > 14) return NO;
        double dx = target.x - current.x, dy = target.y - current.y;
        double distance = hypot(dx, dy);
        if (distance <= 2.25) return YES;
        double step = cursorStep(distance, &velocity, dt);
        expected = CGPointMake(current.x + dx * step / distance, current.y + dy * step / distance);
        CGEventRef move = CGEventCreateMouseEvent(NULL, kCGEventMouseMoved, expected, kCGMouseButtonLeft);
        if (!move) return NO;
        CGEventPost(kCGHIDEventTap, move);
        CFRelease(move);
        (*moves)++;
        next += period;
        uint64_t now = mach_absolute_time();
        if (next < now) next = now;
        mach_wait_until(next);
    }
    return NO;
}

static BOOL operateBobber(pid_t pid, CGWindowID windowID, int width, int height, int x, int y,
                          BOOL click, unsigned *moves, double *rate) {
    if (x < 0 || y < 0 || x >= width || y >= height) return NO;
    NSArray *windows = CFBridgingRelease(CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID));
    for (NSDictionary *window in windows) {
        if ([window[(__bridge NSString *)kCGWindowNumber] unsignedIntValue] != windowID ||
            [window[(__bridge NSString *)kCGWindowOwnerPID] intValue] != pid) continue;
        CGRect bounds;
        if (!CGRectMakeWithDictionaryRepresentation(
                (__bridge CFDictionaryRef)window[(__bridge NSString *)kCGWindowBounds], &bounds) ||
            lround(bounds.size.width) != width || lround(bounds.size.height) != height) return NO;
        CGPoint point = CGPointMake(bounds.origin.x + x, bounds.origin.y + y);
        *rate = motionRate(point);
        if (!moveCursor(pid, point, moves, *rate)) return NO;
        if (!click) return YES;
        CGEventRef down = CGEventCreateMouseEvent(NULL, kCGEventRightMouseDown, point, kCGMouseButtonRight);
        CGEventRef up = CGEventCreateMouseEvent(NULL, kCGEventRightMouseUp, point, kCGMouseButtonRight);
        BOOL sent = NO;
        if (down && up && foregroundGame() == pid) {
            CGPoint cursor = cursorPosition();
            if (hypot(cursor.x - point.x, cursor.y - point.y) <= 3) {
                CGEventSetIntegerValueField(down, kCGMouseEventClickState, 1);
                CGEventSetIntegerValueField(up, kCGMouseEventClickState, 1);
                CGEventSetLocation(down, cursor);
                CGEventSetLocation(up, cursor);
                CGEventPost(kCGHIDEventTap, down);
                usleep(60000);
                CGEventPost(kCGHIDEventTap, up);
                sent = YES;
            }
        }
        if (down) CFRelease(down);
        if (up) CFRelease(up);
        return sent;
    }
    return NO;
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (argc != 2 && argc != 4) return 2;
        NSString *mode = [NSString stringWithUTF8String:argv[1]];
        BOOL mock = [mode isEqual:@"mock"], hid = [mode isEqual:@"hid"];
        BOOL keys = [mode isEqual:@"keys"];
        BOOL mouse = [mode isEqual:@"mouse"];
        CGKeyCode castKey = 0x65, reelKey = 0x6d; // F9 and F10
        if (argc == 4) {
            if (!keys && !mouse) return 2;
            char *castEnd, *reelEnd;
            long castCode = strtol(argv[2], &castEnd, 10);
            long reelCode = strtol(argv[3], &reelEnd, 10);
            if (castEnd == argv[2] || reelEnd == argv[3] || *castEnd || *reelEnd ||
                castCode < 0 || castCode > 127 || reelCode < 0 || reelCode > 127 ||
                (keys && castCode == reelCode)) {
                fputs("Expected distinct macOS virtual key codes.\n", stderr);
                return 2;
            }
            castKey = (CGKeyCode)castCode;
            reelKey = (CGKeyCode)reelCode;
        }
        if ([mode isEqual:@"request-access"]) {
            puts(CGRequestPostEventAccess() ? "Keyboard posting authorized" : "Keyboard posting pending or denied");
            return CGPreflightPostEventAccess() ? 0 : 1;
        }
        if ([mode isEqual:@"probe"]) {
            IOHIDUserDeviceRef p = createPad();
            printf("Virtual gamepad: %s\nKeyboard posting: %s\n", p ? "available" : "unavailable",
                   CGPreflightPostEventAccess() ? "authorized" : "not authorized");
            if (p) CFRelease(p);
            return 0;
        }
        if (!mock && !keys && !mouse && !hid) return 2;
        if ((keys || mouse) && !CGPreflightPostEventAccess()) {
            fputs("Keyboard and mouse posting require macOS authorization; run --request-access.\n", stderr);
            return 1;
        }
        IOHIDUserDeviceRef pad = hid ? createPad() : NULL;
        if (hid && !pad) {
            fputs("macOS denied virtual HID creation (com.apple.developer.hid.virtual.device).\n", stderr);
            return 1;
        }
        if (pad) {
            IOHIDUserDeviceSetDispatchQueue(pad, dispatch_queue_create("wow.fishing.hid", DISPATCH_QUEUE_SERIAL));
            IOHIDUserDeviceActivate(pad);
            if (!sendPad(pad, reportFor(@"neutral"))) { CFRelease(pad); return 1; }
        }
        // Let the parent handle Ctrl+C. Complete an in-flight release, then exit on pipe EOF.
        signal(SIGINT, SIG_IGN);
        setvbuf(stdout, NULL, _IOLBF, 0);
        puts("ready");
        char line[128];
        while (fgets(line, sizeof line, stdin)) @autoreleasepool {
            NSString *cmd = [[NSString stringWithUTF8String:line]
                stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
            if ([cmd isEqual:@"focus"]) {
                puts(mock || foregroundGame() ? "yes" : "no");
                continue;
            }
            if (mouse && [cmd isEqual:@"skill-panel"]) {
                pid_t pid = foregroundGame();
                BOOL sent = pid && CGPreflightPostEventAccess() && tapKey(pid, 0x28); // K
                puts(sent ? "ok" : "Could not toggle the profession panel");
                continue;
            }
            if (mouse && ([cmd hasPrefix:@"click "] || [cmd hasPrefix:@"aim "])) {
                unsigned int window;
                int width, height, x, y;
                char verb[8];
                unsigned moves = 0;
                double rate = 0;
                pid_t pid = foregroundGame();
                BOOL click = [cmd hasPrefix:@"click "];
                BOOL sent = pid && CGPreflightPostEventAccess() &&
                    sscanf(line, "%7s %u %d %d %d %d", verb, &window, &width, &height, &x, &y) == 6 &&
                    operateBobber(pid, window, width, height, x, y, click, &moves, &rate);
                if (sent) {
                    printf("ok %s moves=%u rate=%.0fHz\n", click ? "right-click" : "aim", moves, rate);
                } else {
                    printf("Could not %s the current game window (moves=%u)\n", click ? "click" : "aim at", moves);
                }
                continue;
            }
            BOOL cast = [cmd isEqual:@"cast"];
            if (!cast && (mouse || ![cmd isEqual:@"reel"])) { puts("unknown command"); continue; }
            pid_t pid = mock ? 0 : foregroundGame();
            if (!mock && !pid) { puts("World of Warcraft lost focus"); continue; }
            PadReport pressed = reportFor(cmd), neutral = reportFor(@"neutral");
            BOOL sent = YES;
            if (keys || mouse) {
                sent = CGPreflightPostEventAccess() && tapKey(pid, cast ? castKey : reelKey);
            } else if (hid) {
                sent = sendPad(pad, pressed);
                usleep(60000);
                BOOL released = sendPad(pad, neutral);
                sent = sent && released;
            }
            if (sent && mock) {
                printf("ok %s down[hat=%u buttons=%u] up[hat=%u buttons=%u]\n",
                    cast ? "DpadUp" : "X", pressed.hat, pressed.buttons, neutral.hat, neutral.buttons);
            } else {
                puts(sent ? "ok" : "input output failed");
            }
        }
        if (pad) {
            sendPad(pad, reportFor(@"neutral"));
            IOHIDUserDeviceCancel(pad);
            CFRelease(pad);
        }
        return 0;
    }
}
