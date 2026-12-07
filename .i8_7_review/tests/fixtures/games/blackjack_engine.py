# Minimal isolated test fixture: exact rank values / hand_total contract
# from inspected bba8636c4e17b3e6714116a428abfde7dce5f9ca.
Card=tuple[str,str]
RED_SUITS={'♥','♦'}
VALUES=dict(zip(('2','3','4','5','6','7','8','9','10','J','Q','K','A'),(*range(2,11),10,10,10,11)))
def hand_total(cards):
    total=sum(VALUES[rank] for rank,_ in cards)
    for rank,_ in cards:
        if total<=21:break
        if rank=='A':total-=10
    return total
