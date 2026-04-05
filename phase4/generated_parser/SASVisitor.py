# Generated from C:/Users/iitkv/Downloads/Learning/AI Projects/SAS_Python_Converter/Codes_V3/phase4/SAS.g4 by ANTLR 4.13.1
from antlr4 import *
if "." in __name__:
    from .SASParser import SASParser
else:
    from SASParser import SASParser

# This class defines a complete generic visitor for a parse tree produced by SASParser.

class SASVisitor(ParseTreeVisitor):

    # Visit a parse tree produced by SASParser#program.
    def visitProgram(self, ctx:SASParser.ProgramContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#statement.
    def visitStatement(self, ctx:SASParser.StatementContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#dataStep.
    def visitDataStep(self, ctx:SASParser.DataStepContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#dataStepBody.
    def visitDataStepBody(self, ctx:SASParser.DataStepBodyContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#dataStepStatement.
    def visitDataStepStatement(self, ctx:SASParser.DataStepStatementContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#setStmt.
    def visitSetStmt(self, ctx:SASParser.SetStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#mergeStmt.
    def visitMergeStmt(self, ctx:SASParser.MergeStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#updateStmt.
    def visitUpdateStmt(self, ctx:SASParser.UpdateStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#modifyStmt.
    def visitModifyStmt(self, ctx:SASParser.ModifyStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#byStmt.
    def visitByStmt(self, ctx:SASParser.ByStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#whereStmt.
    def visitWhereStmt(self, ctx:SASParser.WhereStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#keepStmt.
    def visitKeepStmt(self, ctx:SASParser.KeepStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#dropStmt.
    def visitDropStmt(self, ctx:SASParser.DropStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#renameStmt.
    def visitRenameStmt(self, ctx:SASParser.RenameStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#retainStmt.
    def visitRetainStmt(self, ctx:SASParser.RetainStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#arrayStmt.
    def visitArrayStmt(self, ctx:SASParser.ArrayStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#lengthStmt.
    def visitLengthStmt(self, ctx:SASParser.LengthStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#formatStmt.
    def visitFormatStmt(self, ctx:SASParser.FormatStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#informatsStmt.
    def visitInformatsStmt(self, ctx:SASParser.InformatsStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#formatSpec.
    def visitFormatSpec(self, ctx:SASParser.FormatSpecContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#labelStmt.
    def visitLabelStmt(self, ctx:SASParser.LabelStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#attribStmt.
    def visitAttribStmt(self, ctx:SASParser.AttribStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#infileStmt.
    def visitInfileStmt(self, ctx:SASParser.InfileStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#inputStmt.
    def visitInputStmt(self, ctx:SASParser.InputStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#fileStmt.
    def visitFileStmt(self, ctx:SASParser.FileStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#putStmt.
    def visitPutStmt(self, ctx:SASParser.PutStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#outputStmt.
    def visitOutputStmt(self, ctx:SASParser.OutputStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#linkStmt.
    def visitLinkStmt(self, ctx:SASParser.LinkStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#gotoStmt.
    def visitGotoStmt(self, ctx:SASParser.GotoStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#stopStmt.
    def visitStopStmt(self, ctx:SASParser.StopStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#returnStmt.
    def visitReturnStmt(self, ctx:SASParser.ReturnStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#deleteStmt.
    def visitDeleteStmt(self, ctx:SASParser.DeleteStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sumStatement.
    def visitSumStatement(self, ctx:SASParser.SumStatementContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#callStmt.
    def visitCallStmt(self, ctx:SASParser.CallStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#ifStmt.
    def visitIfStmt(self, ctx:SASParser.IfStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#doStmt.
    def visitDoStmt(self, ctx:SASParser.DoStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#selectStmt.
    def visitSelectStmt(self, ctx:SASParser.SelectStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#whenStmt.
    def visitWhenStmt(self, ctx:SASParser.WhenStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#assignStmt.
    def visitAssignStmt(self, ctx:SASParser.AssignStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procStep.
    def visitProcStep(self, ctx:SASParser.ProcStepContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procSort.
    def visitProcSort(self, ctx:SASParser.ProcSortContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procSql.
    def visitProcSql(self, ctx:SASParser.ProcSqlContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlStatement.
    def visitSqlStatement(self, ctx:SASParser.SqlStatementContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlSelect.
    def visitSqlSelect(self, ctx:SASParser.SqlSelectContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlSelectBody.
    def visitSqlSelectBody(self, ctx:SASParser.SqlSelectBodyContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlFromClause.
    def visitSqlFromClause(self, ctx:SASParser.SqlFromClauseContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlJoinClause.
    def visitSqlJoinClause(self, ctx:SASParser.SqlJoinClauseContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlWhereClause.
    def visitSqlWhereClause(self, ctx:SASParser.SqlWhereClauseContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlGroupByClause.
    def visitSqlGroupByClause(self, ctx:SASParser.SqlGroupByClauseContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlHavingClause.
    def visitSqlHavingClause(self, ctx:SASParser.SqlHavingClauseContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlOrderByClause.
    def visitSqlOrderByClause(self, ctx:SASParser.SqlOrderByClauseContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlExprList.
    def visitSqlExprList(self, ctx:SASParser.SqlExprListContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlCaseExpr.
    def visitSqlCaseExpr(self, ctx:SASParser.SqlCaseExprContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlWhenClause.
    def visitSqlWhenClause(self, ctx:SASParser.SqlWhenClauseContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#sqlElseClause.
    def visitSqlElseClause(self, ctx:SASParser.SqlElseClauseContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procMeans.
    def visitProcMeans(self, ctx:SASParser.ProcMeansContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procMeansBody.
    def visitProcMeansBody(self, ctx:SASParser.ProcMeansBodyContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procMeansStmt.
    def visitProcMeansStmt(self, ctx:SASParser.ProcMeansStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procFreq.
    def visitProcFreq(self, ctx:SASParser.ProcFreqContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procFreqBody.
    def visitProcFreqBody(self, ctx:SASParser.ProcFreqBodyContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procFreqStmt.
    def visitProcFreqStmt(self, ctx:SASParser.ProcFreqStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procTranspose.
    def visitProcTranspose(self, ctx:SASParser.ProcTransposeContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procTransposeBody.
    def visitProcTransposeBody(self, ctx:SASParser.ProcTransposeBodyContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procTransposeStmt.
    def visitProcTransposeStmt(self, ctx:SASParser.ProcTransposeStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procAppend.
    def visitProcAppend(self, ctx:SASParser.ProcAppendContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procDatasets.
    def visitProcDatasets(self, ctx:SASParser.ProcDatasetsContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procDatasetsBody.
    def visitProcDatasetsBody(self, ctx:SASParser.ProcDatasetsBodyContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procDatasetsStmt.
    def visitProcDatasetsStmt(self, ctx:SASParser.ProcDatasetsStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procFormat.
    def visitProcFormat(self, ctx:SASParser.ProcFormatContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procFormatBody.
    def visitProcFormatBody(self, ctx:SASParser.ProcFormatBodyContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#valueStmt.
    def visitValueStmt(self, ctx:SASParser.ValueStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procImport.
    def visitProcImport(self, ctx:SASParser.ProcImportContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procExport.
    def visitProcExport(self, ctx:SASParser.ProcExportContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procGeneric.
    def visitProcGeneric(self, ctx:SASParser.ProcGenericContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#genericProcBody.
    def visitGenericProcBody(self, ctx:SASParser.GenericProcBodyContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#genericStmt.
    def visitGenericStmt(self, ctx:SASParser.GenericStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procOptions.
    def visitProcOptions(self, ctx:SASParser.ProcOptionsContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procOption.
    def visitProcOption(self, ctx:SASParser.ProcOptionContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#procOptionValue.
    def visitProcOptionValue(self, ctx:SASParser.ProcOptionValueContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroDef.
    def visitMacroDef(self, ctx:SASParser.MacroDefContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroParams.
    def visitMacroParams(self, ctx:SASParser.MacroParamsContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroParam.
    def visitMacroParam(self, ctx:SASParser.MacroParamContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroBody.
    def visitMacroBody(self, ctx:SASParser.MacroBodyContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroBodyStatement.
    def visitMacroBodyStatement(self, ctx:SASParser.MacroBodyStatementContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroCall.
    def visitMacroCall(self, ctx:SASParser.MacroCallContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroArgs.
    def visitMacroArgs(self, ctx:SASParser.MacroArgsContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroArg.
    def visitMacroArg(self, ctx:SASParser.MacroArgContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroIf.
    def visitMacroIf(self, ctx:SASParser.MacroIfContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroDo.
    def visitMacroDo(self, ctx:SASParser.MacroDoContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroLet.
    def visitMacroLet(self, ctx:SASParser.MacroLetContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroGlobal.
    def visitMacroGlobal(self, ctx:SASParser.MacroGlobalContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroLocal.
    def visitMacroLocal(self, ctx:SASParser.MacroLocalContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroPut.
    def visitMacroPut(self, ctx:SASParser.MacroPutContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroReturn.
    def visitMacroReturn(self, ctx:SASParser.MacroReturnContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#macroAbort.
    def visitMacroAbort(self, ctx:SASParser.MacroAbortContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#globalLetStmt.
    def visitGlobalLetStmt(self, ctx:SASParser.GlobalLetStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#libnameStmt.
    def visitLibnameStmt(self, ctx:SASParser.LibnameStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#filenameStmt.
    def visitFilenameStmt(self, ctx:SASParser.FilenameStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#optionsStmt.
    def visitOptionsStmt(self, ctx:SASParser.OptionsStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#includeStmt.
    def visitIncludeStmt(self, ctx:SASParser.IncludeStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#runStmt.
    def visitRunStmt(self, ctx:SASParser.RunStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#quitStmt.
    def visitQuitStmt(self, ctx:SASParser.QuitStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#emptyStmt.
    def visitEmptyStmt(self, ctx:SASParser.EmptyStmtContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#datasetList.
    def visitDatasetList(self, ctx:SASParser.DatasetListContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#datasetRef.
    def visitDatasetRef(self, ctx:SASParser.DatasetRefContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#datasetListWithOptions.
    def visitDatasetListWithOptions(self, ctx:SASParser.DatasetListWithOptionsContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#datasetRefWithOptions.
    def visitDatasetRefWithOptions(self, ctx:SASParser.DatasetRefWithOptionsContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#datasetOptions.
    def visitDatasetOptions(self, ctx:SASParser.DatasetOptionsContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#datasetOption.
    def visitDatasetOption(self, ctx:SASParser.DatasetOptionContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#expression.
    def visitExpression(self, ctx:SASParser.ExpressionContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#stringLiteral.
    def visitStringLiteral(self, ctx:SASParser.StringLiteralContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#anyTokens.
    def visitAnyTokens(self, ctx:SASParser.AnyTokensContext):
        return self.visitChildren(ctx)


    # Visit a parse tree produced by SASParser#anyToken.
    def visitAnyToken(self, ctx:SASParser.AnyTokenContext):
        return self.visitChildren(ctx)



del SASParser