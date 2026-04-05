/*
 * SAS.g4 — ANTLR4 grammar for SAS Layer 2 (post-macro-expansion)
 *
 * Covers the constructs most common in banking credit risk SAS projects:
 *   - DATA steps with most statement types
 *   - PROC SORT, MEANS, FREQ, SQL, TRANSPOSE, APPEND, FORMAT, DATASETS
 *   - Macro definitions and calls (%macro / %mend / %name())
 *   - LIBNAME, FILENAME, OPTIONS, %LET, %INCLUDE
 *
 * This grammar is designed to run on MACRO-EXPANDED source only.
 * It will fail on unexpanded &variable references — run Phase 3 first.
 *
 * Parser generation:
 *   java -jar antlr-4.13.1-complete.jar -Dlanguage=Python3 \
 *        -o phase4/generated_parser -package sas_parser SAS.g4
 */

grammar SAS;

// ============================================================
// PARSER RULES
// ============================================================

program
    : statement* EOF
    ;

statement
    : dataStep
    | procStep
    | macroDef
    | macroCall
    | libnameStmt
    | filenameStmt
    | optionsStmt
    | globalLetStmt
    | includeStmt
    | runStmt
    | quitStmt
    | emptyStmt
    ;

// ── DATA STEP ────────────────────────────────────────────────

dataStep
    : DATA datasetList SEMI
      dataStepBody
      RUN SEMI
    ;

dataStepBody
    : dataStepStatement*
    ;

dataStepStatement
    : setStmt
    | mergeStmt
    | updateStmt
    | modifyStmt
    | byStmt
    | whereStmt
    | keepStmt
    | dropStmt
    | renameStmt
    | retainStmt
    | arrayStmt
    | lengthStmt
    | formatStmt
    | informatsStmt
    | labelStmt
    | attribStmt
    | infileStmt
    | inputStmt
    | fileStmt
    | putStmt
    | outputStmt
    | callStmt
    | ifStmt
    | doStmt
    | selectStmt
    | deleteStmt
    | sumStatement
    | assignStmt
    | linkStmt
    | gotoStmt
    | stopStmt
    | returnStmt
    | emptyStmt
    ;

setStmt    : SET datasetListWithOptions SEMI ;
mergeStmt  : MERGE datasetListWithOptions SEMI ;
updateStmt : UPDATE datasetListWithOptions SEMI ;
modifyStmt : MODIFY datasetListWithOptions SEMI ;

byStmt     : BY (DESCENDING? WORD)+ SEMI ;
whereStmt  : WHERE expression SEMI ;
keepStmt   : KEEP WORD+ SEMI ;
dropStmt   : DROP WORD+ SEMI ;
renameStmt : RENAME (WORD EQUALS WORD)+ SEMI ;
retainStmt : RETAIN (WORD NUMBER?)+ SEMI ;

arrayStmt
    : ARRAY WORD LBRACE expression RBRACE (DOLLAR? NUMBER?)? WORD* SEMI
    | ARRAY WORD LBRACKET expression RBRACKET (DOLLAR? NUMBER?)? WORD* SEMI
    | ARRAY WORD LBRACE expression RBRACE DOLLAR? TEMP_KEYWORD anyTokens? SEMI
    | ARRAY WORD LBRACKET expression RBRACKET DOLLAR? TEMP_KEYWORD anyTokens? SEMI
    | ARRAY WORD WORD+ SEMI
    ;

// Helper token for _TEMPORARY_ array marker
TEMP_KEYWORD : '_TEMPORARY_' ;

lengthStmt   : LENGTH (WORD DOLLAR? NUMBER)+ SEMI ;
formatStmt   : FORMAT WORD+ formatSpec SEMI ;
informatsStmt: INFORMAT WORD+ formatSpec SEMI ;
formatSpec   : WORD DOT NUMBER? | WORD ;

labelStmt    : LABEL (WORD EQUALS stringLiteral)+ SEMI ;
attribStmt   : ATTRIB anyTokens SEMI ;
infileStmt   : INFILE (stringLiteral | WORD) anyTokens? SEMI ;
inputStmt    : INPUT (WORD DOLLAR? NUMBER? NUMBER?)+ SEMI ;
fileStmt     : FILE (stringLiteral | WORD) anyTokens? SEMI ;
putStmt      : PUT anyTokens SEMI ;
outputStmt   : OUTPUT WORD* SEMI ;
linkStmt     : LINK WORD SEMI ;
gotoStmt     : GOTO WORD SEMI ;
stopStmt     : STOP SEMI ;
returnStmt   : RETURN SEMI ;

// SAS DELETE statement (inside DATA step, not SQL)
deleteStmt   : DELETE SEMI ;

// SAS sum statement: var + expr;  (accumulator pattern — very common in banking SAS)
// Matches: cumbal + balance;   or   total + 1;
sumStatement : WORD OPERATOR expression SEMI ;

callStmt
    : CALL EXECUTE LPAREN anyTokens RPAREN SEMI
    | CALL SYMPUT LPAREN stringLiteral COMMA anyTokens RPAREN SEMI
    | CALL SYMPUTX LPAREN stringLiteral COMMA anyTokens (COMMA anyTokens)? RPAREN SEMI
    | CALL WORD LPAREN anyTokens? RPAREN SEMI
    ;

ifStmt
    : IF expression THEN (SEMI | dataStepStatement)
      (ELSE (SEMI | dataStepStatement))?
    ;

doStmt
    : DO SEMI dataStepBody END SEMI
    | DO WHILE LPAREN expression RPAREN SEMI dataStepBody END SEMI
    | DO UNTIL LPAREN expression RPAREN SEMI dataStepBody END SEMI
    | DO WORD EQUALS expression TO expression (BY expression)? SEMI dataStepBody END SEMI
    ;

selectStmt
    : SELECT LPAREN expression RPAREN SEMI
      whenStmt+
      (OTHERWISE dataStepStatement)?
      END SEMI
    ;

whenStmt
    : WHEN LPAREN expression RPAREN dataStepStatement
    ;

assignStmt
    : WORD (LBRACE expression RBRACE | LBRACKET expression RBRACKET)?
      EQUALS expression SEMI
    ;

// ── PROC STEPS ───────────────────────────────────────────────

procStep
    : procSort
    | procSql
    | procMeans
    | procFreq
    | procTranspose
    | procAppend
    | procDatasets
    | procFormat
    | procImport
    | procExport
    | procGeneric
    ;

procSort
    : PROC SORT procOptions SEMI
      byStmt
      (RUN | QUIT) SEMI
    ;

procSql
    : PROC SQL anyTokens? SEMI
      sqlStatement*
      QUIT SEMI
    ;

sqlStatement
    : CREATE TABLE datasetRef AS sqlSelect SEMI              // SELECT into new table
    | CREATE VIEW datasetRef AS sqlSelect SEMI               // CREATE VIEW
    | INSERT INTO datasetRef anyTokens SEMI
    | UPDATE datasetRef SET anyTokens (WHERE anyTokens)? SEMI
    | DELETE FROM datasetRef (WHERE anyTokens)? SEMI
    | DROP TABLE datasetRef (COMMA datasetRef)* SEMI
    | DROP VIEW  datasetRef (COMMA datasetRef)* SEMI
    | ALTER TABLE datasetRef anyTokens SEMI
    | SELECT sqlSelect SEMI
    | CONNECT TO WORD anyTokens? SEMI
    | EXECUTE LPAREN anyTokens RPAREN BY WORD SEMI
    | DISCONNECT FROM WORD SEMI
    | anyTokens SEMI                                         // fallback
    ;

sqlSelect
    : SELECT sqlSelectBody
      FROM sqlFromClause
      sqlJoinClause*
      sqlWhereClause?
      sqlGroupByClause?
      sqlHavingClause?
      sqlOrderByClause?
    | SELECT anyTokens   // fallback for complex or unrecognised SQL
    ;

sqlSelectBody  : anyTokens ;
sqlFromClause  : datasetRef (COMMA datasetRef)* (WORD datasetRef)? ;  // tables with optional aliases

sqlJoinClause
    : (INNER | LEFT | RIGHT | FULL)? (OUTER)? JOIN datasetRef (WORD)?
      ON anyTokens
    | (CROSS | NATURAL) JOIN datasetRef
    ;

sqlWhereClause : WHERE anyTokens ;

sqlGroupByClause
    : GROUP BY sqlExprList
    ;

sqlHavingClause  : HAVING anyTokens ;
sqlOrderByClause : ORDER BY sqlExprList ;
sqlExprList      : anyTokens (COMMA anyTokens)* ;

// SAS CASE/WHEN inside SELECT
sqlCaseExpr
    : CASE anyTokens? sqlWhenClause+ sqlElseClause? END
    ;

sqlWhenClause : WHEN anyTokens THEN anyTokens ;
sqlElseClause : ELSE anyTokens ;

procMeans
    : PROC (MEANS | SUMMARY) procOptions SEMI
      procMeansBody
      (RUN | QUIT) SEMI
    ;

procMeansBody
    : procMeansStmt*
    ;

procMeansStmt
    : VAR WORD+ SEMI
    | CLASS WORD+ SEMI
    | OUTPUT OUT EQUALS datasetRef anyTokens? SEMI
    | TYPES anyTokens SEMI
    | WAYS anyTokens SEMI
    | anyTokens SEMI
    ;

procFreq
    : PROC FREQ procOptions SEMI
      procFreqBody
      (RUN | QUIT) SEMI
    ;

procFreqBody
    : procFreqStmt*
    ;

procFreqStmt
    : TABLES anyTokens SEMI
    | WEIGHT WORD SEMI
    | anyTokens SEMI
    ;

procTranspose
    : PROC TRANSPOSE procOptions SEMI
      procTransposeBody
      (RUN | QUIT) SEMI
    ;

procTransposeBody
    : procTransposeStmt*
    ;

procTransposeStmt
    : VAR WORD+ SEMI
    | ID WORD+ SEMI
    | BY WORD+ SEMI
    | anyTokens SEMI
    ;

procAppend
    : PROC APPEND anyTokens SEMI
      (RUN | QUIT) SEMI
    ;

procDatasets
    : PROC DATASETS anyTokens? SEMI
      procDatasetsBody
      (RUN | QUIT) SEMI
    ;

procDatasetsBody
    : procDatasetsStmt*
    ;

procDatasetsStmt
    : DELETE WORD+ SEMI
    | RENAME anyTokens SEMI
    | MODIFY anyTokens SEMI
    | anyTokens SEMI
    ;

procFormat
    : PROC FORMAT anyTokens? SEMI
      procFormatBody
      (RUN | QUIT) SEMI
    ;

procFormatBody
    : valueStmt*
    ;

valueStmt
    : VALUE DOLLAR? WORD anyTokens SEMI
    ;

procImport
    : PROC IMPORT anyTokens SEMI
      anyTokens?
      (RUN | QUIT) SEMI
    ;

procExport
    : PROC EXPORT anyTokens SEMI
      anyTokens?
      (RUN | QUIT) SEMI
    ;

procGeneric
    : PROC WORD procOptions? SEMI
      genericProcBody
      (RUN | QUIT) SEMI
    ;

genericProcBody
    : genericStmt*
    ;

genericStmt
    : anyTokens SEMI
    ;

procOptions
    : procOption*
    ;

procOption
    : WORD EQUALS procOptionValue
    | WORD
    ;

procOptionValue
    : WORD DOT WORD    // libref.dataset  e.g. data=dev.d01_acct_extract
    | WORD             // simple name
    | NUMBER
    | stringLiteral
    ;

// ── MACRO LANGUAGE ───────────────────────────────────────────

macroDef
    : MACRO_MACRO WORD (LPAREN macroParams? RPAREN)? (SLASH WORD*)? SEMI
      macroBody
      MACRO_MEND WORD? SEMI
    ;

macroParams
    : macroParam (COMMA macroParam)*
    ;

macroParam
    : WORD (EQUALS anyTokens?)?
    ;

macroBody
    : macroBodyStatement*
    ;

macroBodyStatement
    : statement
    | macroIf
    | macroDo
    | macroLet
    | macroGlobal
    | macroLocal
    | macroPut
    | macroReturn
    | macroAbort
    ;

macroCall
    : PERCENT WORD LPAREN macroArgs? RPAREN SEMI?
    | PERCENT WORD SEMI
    ;

macroArgs
    : macroArg (COMMA macroArg)*
    ;

macroArg
    : WORD EQUALS anyTokens   // keyword arg
    | anyTokens               // positional arg
    ;

macroIf
    : MACRO_IF anyTokens MACRO_THEN (MACRO_DO SEMI | macroBodyStatement)
      (MACRO_ELSE (MACRO_DO SEMI | macroBodyStatement))?
      (MACRO_END SEMI)?
    ;

macroDo
    : MACRO_DO SEMI macroBody MACRO_END SEMI
    | MACRO_DO WORD EQUALS anyTokens MACRO_TO anyTokens (MACRO_BY anyTokens)? SEMI
      macroBody MACRO_END SEMI
    ;

macroLet  : MACRO_LET WORD EQUALS anyTokens? SEMI ;
macroGlobal: MACRO_GLOBAL WORD+ SEMI ;
macroLocal : MACRO_LOCAL WORD+ SEMI ;
macroPut  : MACRO_PUT anyTokens? SEMI ;
macroReturn: MACRO_RETURN SEMI ;
macroAbort : MACRO_ABORT anyTokens? SEMI ;

globalLetStmt : MACRO_LET WORD EQUALS anyTokens? SEMI ;

// ── STANDALONE STATEMENTS ─────────────────────────────────────

libnameStmt
    : LIBNAME WORD (CLEAR | LIST | (WORD? stringLiteral anyTokens?)) SEMI
    ;

filenameStmt
    : FILENAME WORD (CLEAR | (WORD? stringLiteral anyTokens?)) SEMI
    ;

optionsStmt  : OPTIONS anyTokens SEMI ;
includeStmt  : MACRO_INCLUDE stringLiteral anyTokens? SEMI ;
runStmt      : RUN SEMI ;
quitStmt     : QUIT SEMI ;
emptyStmt    : SEMI ;

// ── SHARED ───────────────────────────────────────────────────

datasetList
    : datasetRef (WORD datasetRef)*   // multiple outputs
    ;

datasetRef
    : WORD DOT WORD (LPAREN datasetOptions RPAREN)?
    | WORD (LPAREN datasetOptions RPAREN)?
    ;

datasetListWithOptions
    : datasetRefWithOptions+
    ;

datasetRefWithOptions
    : WORD DOT WORD (LPAREN datasetOptions RPAREN)?
    | WORD (LPAREN datasetOptions RPAREN)?
    ;

datasetOptions
    : datasetOption*
    ;

datasetOption
    : WORD EQUALS (WORD | NUMBER | stringLiteral)
    | WORD
    ;

expression
    : anyTokens
    ;

stringLiteral
    : SINGLE_STRING
    | DOUBLE_STRING
    ;

anyTokens
    : anyToken+
    ;

anyToken
    : WORD | NUMBER | EQUALS | DOT | COMMA | LPAREN | RPAREN
    | LBRACE | RBRACE | LBRACKET | RBRACKET | DOLLAR | SLASH
    | OPERATOR | SINGLE_STRING | DOUBLE_STRING | PERCENT | COLON
    | AT | HASH | BANG | TILDE | QUESTION | MACRO_REF
    | DATE_LITERAL | DATETIME_LITERAL | TIME_LITERAL
    | SPECIAL_MISSING
    | INNER | OUTER | LEFT | RIGHT | FULL | CROSS | NATURAL
    | GROUP | ORDER | HAVING | CASE | BETWEEN | ON
    | CALCULATED | DISCONNECT | VIEW
    | SPECIAL_MISSING | MISSING_DOT | TEMP_KEYWORD
    ;

// ============================================================
// LEXER RULES
// ============================================================

// ── Keywords (case-insensitive via fragments) ─────────────────

DATA        : D A T A ;
SET         : S E T ;
MERGE       : M E R G E ;
UPDATE      : U P D A T E ;
MODIFY      : M O D I F Y ;
BY          : B Y ;
WHERE       : W H E R E ;
KEEP        : K E E P ;
DROP        : D R O P ;
RENAME      : R E N A M E ;
RETAIN      : R E T A I N ;
ARRAY       : A R R A Y ;
LENGTH      : L E N G T H ;
FORMAT      : F O R M A T ;
INFORMAT    : I N F O R M A T ;
LABEL       : L A B E L ;
ATTRIB      : A T T R I B ;
INFILE      : I N F I L E ;
INPUT       : I N P U T ;
FILE        : F I L E ;
PUT         : P U T ;
OUTPUT      : O U T P U T ;
IF          : I F ;
THEN        : T H E N ;
ELSE        : E L S E ;
DO          : D O ;
WHILE       : W H I L E ;
UNTIL       : U N T I L ;
TO          : T O ;
END         : E N D ;
SELECT      : S E L E C T ;
WHEN        : W H E N ;
OTHERWISE   : O T H E R W I S E ;
CALL        : C A L L ;
EXECUTE     : E X E C U T E ;
SYMPUT      : S Y M P U T ;
SYMPUTX     : S Y M P U T X ;
LINK        : L I N K ;
GOTO        : G O T O ;
STOP        : S T O P ;
RETURN      : R E T U R N ;
DESCENDING  : D E S C E N D I N G ;
PROC        : P R O C ;
SORT        : S O R T ;
SQL         : S Q L ;
MEANS       : M E A N S ;
SUMMARY     : S U M M A R Y ;
FREQ        : F R E Q ;
TRANSPOSE   : T R A N S P O S E ;
APPEND      : A P P E N D ;
DATASETS    : D A T A S E T S ;
DELETE      : D E L E T E ;
TABLES      : T A B L E S ;
WEIGHT      : W E I G H T ;
VAR         : V A R ;
CLASS       : C L A S S ;
TYPES       : T Y P E S ;
WAYS        : W A Y S ;
ID          : I D ;
VALUE       : V A L U E ;
CREATE      : C R E A T E ;
TABLE       : T A B L E ;
AS          : A S ;
INSERT      : I N S E R T ;
INTO        : I N T O ;
ALTER       : A L T E R ;
FROM        : F R O M ;
CONNECT     : C O N N E C T ;
IMPORT      : I M P O R T ;
EXPORT      : E X P O R T ;
OUT         : O U T ;
RUN         : R U N ;
QUIT        : Q U I T ;
LIBNAME     : L I B N A M E ;
FILENAME    : F I L E N A M E ;
OPTIONS     : O P T I O N S ;
CLEAR       : C L E A R ;
LIST        : L I S T ;
INNER       : I N N E R ;
OUTER       : O U T E R ;
LEFT        : L E F T ;
RIGHT       : R I G H T ;
FULL        : F U L L ;
CROSS       : C R O S S ;
NATURAL     : N A T U R A L ;
GROUP       : G R O U P ;
ORDER       : O R D E R ;
HAVING      : H A V I N G ;
CASE        : C A S E ;
BETWEEN     : B E T W E E N ;
ON          : O N ;
CONTAINS    : C O N T A I N S ;
CALCULATED  : C A L C U L A T E D ;
DISCONNECT  : D I S C O N N E C T ;
VIEW        : V I E W ;

// ── Macro keywords ────────────────────────────────────────────
MACRO_MACRO  : '%' M A C R O ;
MACRO_MEND   : '%' M E N D ;
MACRO_IF     : '%' I F ;
MACRO_THEN   : '%' T H E N ;
MACRO_ELSE   : '%' E L S E ;
MACRO_DO     : '%' D O ;
MACRO_END    : '%' E N D ;
MACRO_LET    : '%' L E T ;
MACRO_GLOBAL : '%' G L O B A L ;
MACRO_LOCAL  : '%' L O C A L ;
MACRO_PUT    : '%' P U T ;
MACRO_RETURN : '%' R E T U R N ;
MACRO_ABORT  : '%' A B O R T ;
MACRO_TO     : '%' T O ;
MACRO_BY     : '%' B Y ;
MACRO_INCLUDE: '%' I N C L U D E ;

// Macro variable reference (unexpanded — should not appear after Phase 3)
MACRO_REF    : '&' [A-Za-z_] [A-Za-z0-9_]* '.'? ;

// Percent sign for generic macro calls
PERCENT      : '%' ;

// ── Punctuation ───────────────────────────────────────────────
SEMI         : ';' ;
LPAREN       : '(' ;
RPAREN       : ')' ;
LBRACE       : '{' ;
RBRACE       : '}' ;
LBRACKET     : '[' ;
RBRACKET     : ']' ;
EQUALS       : '=' ;
DOT          : '.' ;
COMMA        : ',' ;
DOLLAR       : '$' ;
SLASH        : '/' ;
COLON        : ':' ;
AT           : '@' ;
HASH         : '#' ;
BANG         : '!' ;
TILDE        : '~' ;
QUESTION     : '?' ;

// ── Operators ─────────────────────────────────────────────────
OPERATOR
    : '+' | '-' | '*' | '**' | '<' | '>' | '<=' | '>=' | '~=' | '^='
    | '|' | '||' | '&' | '^' | '~'
    ;

// ── Literals ─────────────────────────────────────────────────
// SAS date literals: '31DEC2023'd  '01JAN2024'D
DATE_LITERAL
    : SINGLE_STRING D
    | DOUBLE_STRING D
    ;

// SAS datetime literals: '01JAN2024:00:00:00'dt
DATETIME_LITERAL
    : SINGLE_STRING D T
    | DOUBLE_STRING D T
    ;

// SAS time literals: '09:30:00't
TIME_LITERAL
    : SINGLE_STRING T
    | DOUBLE_STRING T
    ;

// SAS special missing values: .A .B ... .Z ._
// These must be defined before NUMBER to take lexer priority
SPECIAL_MISSING
    : '.' [A-Za-z_]
    ;

// SAS regular missing value (numeric)
MISSING_DOT
    : '.'
    ;

// SAS special missing values: .A through .Z and ._
SPECIAL_MISSING
    : DOT [A-Za-z_]
    ;


NUMBER
    : [0-9]+ ('.' [0-9]*)? ([Ee] [+-]? [0-9]+)?
    | '.' [0-9]+
    ;

SINGLE_STRING
    : '\'' (~'\'' | '\'\'')*  '\''
    ;

DOUBLE_STRING
    : '"' (~'"' | '""')* '"'
    ;

// ── Identifiers ───────────────────────────────────────────────
WORD
    : [A-Za-z_] [A-Za-z0-9_]*
    ;

// ── Ignored ──────────────────────────────────────────────────
BLOCK_COMMENT : '/*' .*? '*/' -> skip ;
LINE_COMMENT  : '*' ~[/] .*? ';' -> skip ;
WS            : [ \t\r\n]+ -> skip ;

// ── Case-insensitive fragments ────────────────────────────────
fragment A : [aA]; fragment B : [bB]; fragment C : [cC]; fragment D : [dD];
fragment E : [eE]; fragment F : [fF]; fragment G : [gG]; fragment H : [hH];
fragment I : [iI]; fragment J : [jJ]; fragment K : [kK]; fragment L : [lL];
fragment M : [mM]; fragment N : [nN]; fragment O : [oO]; fragment P : [pP];
fragment Q : [qQ]; fragment R : [rR]; fragment S : [sS]; fragment T : [tT];
fragment U : [uU]; fragment V : [vV]; fragment W : [wW]; fragment X : [xX];
fragment Y : [yY]; fragment Z : [zZ];
