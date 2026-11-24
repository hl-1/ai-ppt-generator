#import <Foundation/Foundation.h>
#import <Vision/Vision.h>

static NSArray *box(CGRect r) {
    return @[@(r.origin.x), @(1 - CGRectGetMaxY(r)), @(CGRectGetMaxX(r)), @(1 - r.origin.y)];
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc < 2 || argc > 3) return 1;
        VNRecognizeTextRequest *request = [[VNRecognizeTextRequest alloc] init];
        request.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
        request.usesLanguageCorrection = NO;
        // Internal locators use Latin letters and digits. Keeping the recognizer
        // on this alphabet also avoids the uncalibrated 0.5 bilingual scores.
        request.recognitionLanguages = argc == 3 ? @[@"zh-Hans", @"en-US"] : @[@"en-US"];
        NSURL *url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[1]]];
        VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithURL:url options:@{}];
        NSError *error = nil;
        if (![handler performRequests:@[request] error:&error]) return 2;
        NSMutableArray *lines = [NSMutableArray array];
        for (VNRecognizedTextObservation *observation in request.results) {
            VNRecognizedText *candidate = [[observation topCandidates:1] firstObject];
            if (!candidate) continue;
            NSMutableArray *characters = [NSMutableArray array];
            for (NSUInteger i = 0; i < candidate.string.length; i++) {
                NSRange range = NSMakeRange(i, 1);
                VNRectangleObservation *bounds = [candidate boundingBoxForRange:range error:nil];
                [characters addObject:@{
                    @"text": [candidate.string substringWithRange:range],
                    @"box": bounds ? box(bounds.boundingBox) : [NSNull null]
                }];
            }
            [lines addObject:@{
                @"text": candidate.string, @"confidence": @(candidate.confidence),
                @"box": box(observation.boundingBox), @"characters": characters
            }];
        }
        NSData *data = [NSJSONSerialization dataWithJSONObject:lines options:0 error:&error];
        if (!data) return 3;
        [[NSFileHandle fileHandleWithStandardOutput] writeData:data];
    }
    return 0;
}
