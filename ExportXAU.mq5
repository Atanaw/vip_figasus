//+------------------------------------------------------------------+
//| ExportXAU.mq5  -  exports OHLC history for all six timeframes     |
//| Run on your own MT5 terminal (File > Open Data Folder > MQL5 >    |
//| Scripts). Output goes to the shared Common\Files folder:          |
//|   XAUUSD_1D.csv, XAUUSD_4H.csv, XAUUSD_1H.csv, XAUUSD_15M.csv,    |
//|   XAUUSD_5M.csv, XAUUSD_1M.csv                                    |
//| Read-only: this script never places or modifies orders.           |
//| Before running: Tools > Options > Charts > Max bars in chart =    |
//| Unlimited, then restart MT5, so deep history can be copied.       |
//+------------------------------------------------------------------+
#property script_show_inputs
#property strict

input string   InpSymbol = "XAUUSD";          // broker symbol (e.g. XAUUSD or GOLD)
input datetime InpFrom   = D'2000.01.01 00:00';

void OnStart()
{
   ENUM_TIMEFRAMES tfs[]  = {PERIOD_D1, PERIOD_H4, PERIOD_H1, PERIOD_M15, PERIOD_M5, PERIOD_M1};
   string          names[] = {"1D", "4H", "1H", "15M", "5M", "1M"};

   if(!SymbolSelect(InpSymbol, true))
   {
      PrintFormat("Symbol %s not found in Market Watch.", InpSymbol);
      return;
   }
   int digits = (int)SymbolInfoInteger(InpSymbol, SYMBOL_DIGITS);

   for(int k = 0; k < ArraySize(tfs); k++)
   {
      MqlRates r[];
      int n = -1;
      for(int tries = 0; tries < 6; tries++)       // first call often only triggers the history download
      {
         n = CopyRates(InpSymbol, tfs[k], InpFrom, TimeCurrent(), r);
         if(n > 0) break;
         Sleep(2000);
      }
      if(n <= 0)
      {
         PrintFormat("%s: no data (error %d)", names[k], GetLastError());
         continue;
      }

      string fn = InpSymbol + "_" + names[k] + ".csv";
      int h = FileOpen(fn, FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_COMMON, ',');
      if(h == INVALID_HANDLE)
      {
         PrintFormat("%s: cannot open %s (error %d)", names[k], fn, GetLastError());
         continue;
      }
      FileWrite(h, "time", "open", "high", "low", "close", "tick_volume");
      for(int i = 0; i < n; i++)
         FileWrite(h, TimeToString(r[i].time, TIME_DATE | TIME_MINUTES),
                   DoubleToString(r[i].open, digits), DoubleToString(r[i].high, digits),
                   DoubleToString(r[i].low, digits),  DoubleToString(r[i].close, digits),
                   (string)r[i].tick_volume);
      FileClose(h);
      PrintFormat("%s: %d bars, %s to %s -> %s", names[k], n,
                  TimeToString(r[0].time), TimeToString(r[n - 1].time), fn);
   }
   Print("Export finished. Files are in the terminal's Common\\Files folder.");
}
