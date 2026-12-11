const js = require('@eslint/js');
const globals = require('globals');
const tsParser = require('@typescript-eslint/parser');
const prettierPlugin = require('eslint-plugin-prettier');
const prettierConfig = require('eslint-config-prettier');

module.exports = [
    js.configs.recommended,
    prettierConfig,
    {
        files: ['**/*.ts'],
        languageOptions: {
            parser: tsParser,
            sourceType: 'module',
            globals: {
                ...globals.node,
                ...globals.es2015,
                ...globals.mocha,
            },
        },
        plugins: {
            prettier: prettierPlugin,
        },
        rules: {
            semi: ['error', 'always'],
            'prettier/prettier': 'error',
            'no-unused-vars': 'warn',
        },
    },
];
