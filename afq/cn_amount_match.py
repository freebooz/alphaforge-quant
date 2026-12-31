"""Cross-check trade amounts and historical bars before research use."""


def attach_amount(db, root):
    db.read_parquet(str(root / "amount-days" / "*.parquet")).create_view("money")
    db.execute("""create temp view matched as
      with amounts as (select symbol,day,min(amount) as yuan,min(lots) as lots,min(close) as price
          from money where amount>0 and isfinite(amount) group by 1,2
          having min(amount)=max(amount) and min(close)=max(close) and min(lots)=max(lots))
      select r.* exclude(turnover),coalesce(r.turnover,
        case when abs(r.close-a.price)<.005 and abs(r.volume-a.lots)<=1
          and a.yuan/(100*r.volume) between r.low-.01 and r.high+.01
        then a.yuan/1000 end) as turnover
      from recent r left join amounts a using(symbol,day)""")
