var fs = require('graceful-fs');
var path = require('path');

var file = module.exports = {};

file.exists = function() {
  var filepath = path.join.apply(path, arguments);
  return fs.existsSync(filepath);
};

function unsupportedExpansion() {
  throw new Error('Telemetry artifact uploads require explicit file paths; archiver-utils file expansion is disabled');
}

file.expand = unsupportedExpansion;
file.expandMapping = unsupportedExpansion;
file.normalizeFilesArray = unsupportedExpansion;