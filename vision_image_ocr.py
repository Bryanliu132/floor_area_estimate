"""Call Apple Vision text recognition on a Pillow image."""
from io import BytesIO
import unicodedata

from Foundation import NSData
from Vision import VNImageRequestHandler, VNRecognizeTextRequest, VNRequestTextRecognitionLevelAccurate


def read_text(image, languages):
    with BytesIO() as buffer:
        image.save(buffer, format="PNG")
        data = buffer.getvalue()
    request = VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(languages)
    request.setUsesLanguageCorrection_(False)
    handler = VNImageRequestHandler.alloc().initWithData_options_(
        NSData.dataWithBytes_length_(data, len(data)), {}
    )
    success, error = handler.performRequests_error_([request], None)
    if not success:
        raise RuntimeError(str(error))
    for observation in request.results() or []:
        candidates = observation.topCandidates_(1)
        if not candidates:
            continue
        box = observation.boundingBox()
        yield (
            unicodedata.normalize("NFKC", candidates[0].string()).replace(" ", ""),
            box.origin.x + box.size.width / 2,
            box.origin.y + box.size.height / 2,
        )
