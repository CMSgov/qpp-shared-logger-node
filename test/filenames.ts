'use strict';

const assert = require('chai').assert;
import * as filenames from '../src/filenames';

describe('filenames', function () {
    context('#accessLogFilenameGenerator', function () {
        it('should return the default filename when no rotation args are provided', function () {
            const filename = filenames.accessLogFilenameGenerator({
                projectSlug: 'test',
                accessLog: {},
            })(null);
            assert.equal(filename, 'access.log');
        });
        it('should return a custom filename when no rotation args are provided', function () {
            const filename = filenames.accessLogFilenameGenerator({
                projectSlug: 'test',
                accessLog: { logFilenamePrefix: 'http' },
            })(null);
            assert.equal(filename, 'http.log');
        });
        it('should include the date in the filename when rotation args are provided', function () {
            const time = new Date(2017, 0, 5); // Jan 5
            const filename = filenames.accessLogFilenameGenerator({
                projectSlug: 'test',
                accessLog: {},
            })({ time, index: 0 });
            assert.equal(filename, 'access.20170105.log');
        });
        it('should include the date and the file index in the filename when time and index are provided', function () {
            const time = new Date(2017, 10, 2); // Nov 2
            const filename = filenames.accessLogFilenameGenerator({
                projectSlug: 'test',
                accessLog: {},
            })({ time, index: 3 });
            assert.equal(filename, 'access.20171102.log.3');
        });
    });
});
