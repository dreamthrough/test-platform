// macOS Vision OCR. Only read the uploaded bytes from standard input.
ObjC.import('Foundation')
ObjC.import('Vision')
function recognize() {
  const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile
  const request = $.VNRecognizeTextRequest.alloc.init
  request.recognitionLanguages = ['zh-Hans','en-US']
  request.usesLanguageCorrection = false
  const handler = $.VNImageRequestHandler.alloc.initWithDataOptions(data, $.NSDictionary.dictionary)
  if (!handler.performRequestsError($.NSArray.arrayWithObject(request), null)) throw Error('OCR failed')
  const results = request.results
  const lines = []
  for (let i=0; i<results.count; ++i) {
    const candidates = results.objectAtIndex(i).topCandidates(1)
    if (candidates.count) lines.push(ObjC.unwrap(candidates.firstObject.string))
  }
  return lines.join('\n')
}
recognize()
